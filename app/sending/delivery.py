"""Esiti di consegna dal servizio reale: consegnato, rimbalzi, reclami (RF-08, scenario T-14).

Si leggono con le API di Brevo (`GET /v3/smtp/statistics/events`), con la chiave API
dell'account dell'azienda (`<account>_API_KEY` nel .env), a ogni «Ricevi e classifica» o con
`messaging.cli esiti`. Più avanti, con il server in HTTPS, arriveranno via webhook: gli
effetti restano questi (`apply_events`).

Un evento si collega al messaggio inviato dal tag `sollecito-<id>` (intestazione
`X-Mailin-Tag` messa dal trasporto), altrimenti dal Message-ID o dalla risposta del server
SMTP salvata all'invio; l'indirizzo dell'evento deve essere tra i destinatari del messaggio.
Nel dubbio l'evento non si collega a niente (nessun effetto, solo contato). Ogni evento si
registra una volta (`delivery_event`): rileggere gli stessi giorni non cambia nulla.

Effetti:
- consegnato: il messaggio diventa «consegnato»;
- rimbalzo temporaneo: nessun effetto, il servizio ritenta; dopo 72 ore senza consegna si
  tratta come definitivo;
- rimbalzo definitivo (indirizzo inesistente): il referente con quell'indirizzo è disattivato
  e non riceve più nulla; il messaggio è «respinto» se nessun destinatario diretto l'ha
  ricevuto; senza altri indirizzi validi il cliente resta senza email (`contact_missing`):
  le azioni successive escono con il problema `manca_email` e passano da una persona;
- non consegnato per blocco o errore del servizio: messaggio «respinto», il referente resta
  (decide una persona);
- segnalato come spam o disiscrizione: blocco del cliente «segnalato come spam», fino a revoca
  di una persona, e avviso nella pagina Giornata;
- aperture e clic: ignorati (tracciamento spento).
Allarme se in un giorno d'invio i messaggi respinti superano il 5% degli inviati (specifica,
sez. alert): lo si vede nella pagina Giornata, con l'interruttore degli invii a portata.
"""

import json
import os
import re
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.dunning.manual import create_hold
from app.models import Contact, Event, Hold, Message, Tenant
from app.models.enums import ActorType, HoldReason, MessageDirection, MessageStatus
from app.sending.transport import SendError, real_sending_problem, tls_context

ACTOR = "consegna"
DELIVERED, SOFT, HARD, BLOCKED, COMPLAINT = (
    "consegnato", "rimbalzo_temporaneo", "rimbalzo_definitivo", "non_consegnato", "reclamo",
)  # fmt: skip
# Eventi di Brevo -> esito. Ignorati: requests (inviato), opened, clicks, loadedByProxy
# (tracciamento spento) e bounces (somma di soft e hard: li conterebbe due volte).
BREVO_KINDS = {
    "delivered": DELIVERED,
    "softBounces": SOFT,
    "deferred": SOFT,
    "hardBounces": HARD,
    "invalid": HARD,
    "blocked": BLOCKED,
    "error": BLOCKED,
    "spam": COMPLAINT,
    "unsubscribed": COMPLAINT,
}
SOFT_LIMIT = timedelta(hours=72)  # rimbalzo temporaneo non risolto: si tratta come definitivo
BOUNCE_ALARM = Decimal("0.05")  # respinti oltre il 5% degli inviati del giorno
ALARM_DAYS = 7  # giorni d'invio ricontrollati per l'allarme
TAG_RE = re.compile(r"sollecito-(\d+)")


@dataclass(frozen=True)
class DeliveryEvent:
    kind: str
    email: str
    at: datetime  # UTC
    ref: str = ""  # identificativo del messaggio presso il servizio
    tag: str | None = None
    reason: str | None = None

    @property
    def key(self) -> str:
        return f"{self.kind}|{self.email}|{self.at.isoformat()}|{self.ref}"


@dataclass
class DeliveryResult:
    counts: Counter = field(default_factory=Counter)  # per esito
    unmatched: int = 0  # eventi che non si collegano con certezza a un nostro messaggio
    duplicates: int = 0  # già registrati
    bounced: list[int] = field(default_factory=list)  # messaggi respinti
    deactivated: list[str] = field(default_factory=list)  # indirizzi dei referenti disattivati
    contact_missing: list[int] = field(default_factory=list)  # clienti rimasti senza email
    complaints: list[int] = field(default_factory=list)  # clienti bloccati per spam
    alarms: list[str] = field(default_factory=list)


# --- lettura da Brevo --------------------------------------------------------------------


def _when(text: str) -> datetime:
    at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return at.astimezone(UTC) if at.tzinfo else at.replace(tzinfo=UTC)


def parse_brevo(data: dict) -> list[DeliveryEvent]:
    """Risposta di `GET /v3/smtp/statistics/events` -> eventi che contano (vedi in cima)."""
    out = []
    for e in data.get("events") or []:
        kind = BREVO_KINDS.get(str(e.get("event", "")))
        if kind is None or not e.get("email") or not e.get("date"):
            continue
        out.append(DeliveryEvent(kind, str(e["email"]).strip().lower(), _when(str(e["date"])),
                                 str(e.get("messageId") or ""), e.get("tag") or None,
                                 e.get("reason") or None))  # fmt: skip
    return out


def brevo_open(request: urllib.request.Request, timeout: float):
    """Richiesta HTTPS all'API di Brevo, con i certificati di `certifi` (vedi transport)."""
    return urllib.request.urlopen(request, timeout=timeout, context=tls_context())


class BrevoEvents:
    """Eventi delle email transazionali dell'account Brevo di un'azienda."""

    url = "https://api.brevo.com/v3/smtp/statistics/events"
    page = 2500

    def __init__(self, api_key: str, opener=brevo_open):
        self.api_key, self.opener = api_key, opener

    def fetch(self, start: date, end: date) -> list[DeliveryEvent]:
        events, offset = [], 0
        while True:
            query = urllib.parse.urlencode({
                "startDate": start.isoformat(), "endDate": end.isoformat(),
                "limit": self.page, "offset": offset, "sort": "asc",
            })  # fmt: skip
            request = urllib.request.Request(
                f"{self.url}?{query}",
                headers={"api-key": self.api_key, "accept": "application/json"},
            )
            try:
                with self.opener(request, timeout=30) as r:
                    data = json.load(r)
            except (OSError, ValueError) as exc:
                raise SendError(f"esiti di consegna non letti da Brevo: {exc}") from exc
            batch = data.get("events") or []
            events += parse_brevo(data)
            if len(batch) < self.page:
                return events
            offset += self.page


def events_source(cfg: TenantConfig) -> BrevoEvents | None:
    """Da dove leggere gli esiti dell'azienda: None se su questa macchina si usa Mailpit."""
    if real_sending_problem(cfg):
        return None
    if cfg.messaging.delivery.provider != "brevo":
        # SES: esiti dalla coda SQS del configuration set (passo 2 del piano SES).
        return None
    name = f"{cfg.messaging.delivery.account}_API_KEY"
    key = os.environ.get(name, "").strip()
    if not key:
        raise SendError(f"chiave API Brevo mancante: {name} in .env")
    return BrevoEvents(key)


# --- effetti -----------------------------------------------------------------------------


class DeliveryApplier:
    def __init__(self, session: Session, tenant: Tenant, today: date):
        self.session, self.tenant, self.today = session, tenant, today
        self.result = DeliveryResult()

    def apply(self, events: list[DeliveryEvent]) -> DeliveryResult:
        for ev in sorted(events, key=lambda e: e.at):
            self.one(ev)
        self.session.flush()
        return self.result

    def find(self, ev: DeliveryEvent) -> Message | None:
        base = select(Message).where(
            Message.tenant_id == self.tenant.id, Message.direction == MessageDirection.OUTBOUND
        )
        found = None
        tag = TAG_RE.search(ev.tag or "")
        ref = ev.ref.strip().strip("<>")
        if tag:
            found = self.session.scalar(base.where(Message.id == int(tag.group(1))))
        elif ref:
            found = self.session.scalar(base.where(Message.internet_message_id == ref))
            if found is None and len(ref) >= 8:
                found = self.session.scalar(
                    base.where(Message.provider_message_id.contains(ref)).limit(1)
                )
        if found is None:
            return None
        addresses = {a.lower() for a in (*found.to_addresses, *(found.cc_addresses or ()))}
        return found if ev.email in addresses else None

    def one(self, ev: DeliveryEvent) -> None:
        msg = self.find(ev)
        if msg is None:
            self.result.unmatched += 1
            return
        if self.seen(ev):
            self.result.duplicates += 1
            return
        self.record(msg, ev)
        self.result.counts[ev.kind] += 1
        if ev.kind == DELIVERED and msg.status == MessageStatus.SENT:
            msg.status = MessageStatus.DELIVERED
        elif ev.kind in (HARD, BLOCKED):
            self.not_delivered(msg, ev)
        elif ev.kind == COMPLAINT:
            self.complaint(msg, ev)

    def seen(self, ev: DeliveryEvent) -> bool:
        return bool(self.session.scalar(
            select(func.count(Event.id)).where(
                Event.tenant_id == self.tenant.id,
                Event.event_type == "delivery_event",
                Event.payload["chiave"].astext == ev.key,
            )
        ))  # fmt: skip

    def record(self, msg: Message, ev: DeliveryEvent) -> None:
        self.event("delivery_event", "message", msg.id, msg.customer_id, ev.reason,
                   {"chiave": ev.key, "esito": ev.kind, "email": ev.email,
                    "quando": ev.at.isoformat(), "rif": ev.ref})  # fmt: skip
        self.session.flush()

    def not_delivered(self, msg: Message, ev: DeliveryEvent) -> None:
        if ev.kind == HARD and msg.customer_id is not None:
            self.invalidate(msg, ev)
        direct = {a.lower() for a in msg.to_addresses}
        failed = set(self.session.scalars(
            select(Event.payload["email"].astext).where(
                Event.tenant_id == self.tenant.id,
                Event.event_type == "delivery_event",
                Event.entity_id == msg.id,
                Event.payload["esito"].astext.in_((HARD, BLOCKED)),
            )
        ))  # fmt: skip
        if direct <= failed and msg.status != MessageStatus.BOUNCED:
            msg.status = MessageStatus.BOUNCED
            self.result.bounced.append(msg.id)

    def invalidate(self, msg: Message, ev: DeliveryEvent) -> None:
        contacts = self.session.scalars(
            select(Contact).where(
                Contact.tenant_id == self.tenant.id,
                Contact.customer_id == msg.customer_id,
                func.lower(Contact.email) == ev.email,
                Contact.active,
            )
        ).all()
        for c in contacts:
            c.active = False
            self.result.deactivated.append(ev.email)
            self.event("contact_invalidated", "contact", c.id, msg.customer_id,
                       f"rimbalzo definitivo: {ev.reason or 'indirizzo inesistente'}",
                       {"email": ev.email, "messaggio": msg.id})  # fmt: skip
        self.session.flush()
        left = self.session.scalar(
            select(func.count(Contact.id)).where(
                Contact.tenant_id == self.tenant.id,
                Contact.customer_id == msg.customer_id,
                Contact.active,
                Contact.email.is_not(None),
            )
        )
        if contacts and not left:
            self.result.contact_missing.append(msg.customer_id)
            self.event("contact_missing", "customer", msg.customer_id, msg.customer_id,
                       "nessun indirizzo email valido dopo il rimbalzo",
                       {"messaggio": msg.id})  # fmt: skip

    def complaint(self, msg: Message, ev: DeliveryEvent) -> None:
        if msg.customer_id is None:
            return
        active = self.session.scalar(
            select(func.count(Hold.id)).where(
                Hold.tenant_id == self.tenant.id,
                Hold.customer_id == msg.customer_id,
                Hold.reason == HoldReason.SPAM_COMPLAINT,
                Hold.released_at.is_(None),
            )
        )
        if active:
            return
        note = (f"{ev.email} ha segnalato come spam il messaggio {msg.id} "
                f"({ev.at:%d/%m/%Y}): niente invii finché una persona non verifica")  # fmt: skip
        create_hold(self.session, self.tenant, msg.customer_id, ACTOR, note, on=self.today,
                    reason=HoldReason.SPAM_COMPLAINT, actor_type=ActorType.SYSTEM)  # fmt: skip
        self.result.complaints.append(msg.customer_id)

    def expire_soft(self, now: datetime) -> None:
        """Rimbalzi temporanei di messaggi mai consegnati, più vecchi di 72 ore."""
        rows = self.session.execute(
            select(Event.entity_id, Event.payload).where(
                Event.tenant_id == self.tenant.id,
                Event.event_type == "delivery_event",
                Event.payload["esito"].astext == SOFT,
            )
        ).all()
        first: dict[tuple[int, str], dict] = {}
        for msg_id, payload in rows:
            k = (msg_id, payload["email"])
            if k not in first or payload["quando"] < first[k]["quando"]:
                first[k] = payload
        for (msg_id, email), payload in first.items():
            at = datetime.fromisoformat(payload["quando"])
            msg = self.session.get(Message, msg_id)
            if msg.status != MessageStatus.SENT or now - at < SOFT_LIMIT:
                continue
            self.one(DeliveryEvent(HARD, email, at + SOFT_LIMIT, payload.get("rif") or "",
                                   f"sollecito-{msg_id}",
                                   "rimbalzo temporaneo non risolto in 72 ore"))  # fmt: skip

    def alarms(self) -> None:
        start = self.today - timedelta(days=ALARM_DAYS)
        sent = self.session.execute(
            select(Event.payload["data"].astext, Event.entity_id).where(
                Event.tenant_id == self.tenant.id,
                Event.event_type == "message_sent",
                Event.payload["data"].astext >= start.isoformat(),
                Event.entity_id.is_not(None),
            )
        ).all()
        by_day: dict[str, list[int]] = {}
        for day, msg_id in sent:
            by_day.setdefault(day, []).append(msg_id)
        for day, ids in sorted(by_day.items()):
            bounced = self.session.scalar(
                select(func.count(Message.id)).where(
                    Message.id.in_(ids), Message.status == MessageStatus.BOUNCED
                )
            )
            if not bounced or Decimal(bounced) / len(ids) <= BOUNCE_ALARM:
                continue
            text = (f"respinti {bounced} messaggi su {len(ids)} inviati il "
                    f"{date.fromisoformat(day):%d/%m/%Y} (oltre il 5%): controllare gli "
                    "indirizzi ed eventualmente sospendere gli invii")  # fmt: skip
            self.result.alarms.append(text)
            done = self.session.scalar(
                select(func.count(Event.id)).where(
                    Event.tenant_id == self.tenant.id,
                    Event.event_type == "bounce_rate_alarm",
                    Event.payload["giorno_invio"].astext == day,
                )
            )
            if not done:
                payload = {"giorno_invio": day, "inviati": len(ids), "respinti": bounced}
                self.event("bounce_rate_alarm", None, None, None, text, payload)

    def event(self, event_type, entity_type, entity_id, customer_id, reason, payload) -> None:
        self.session.add(Event(
            tenant_id=self.tenant.id, actor_type=ActorType.SYSTEM, actor=ACTOR,
            event_type=event_type, entity_type=entity_type, entity_id=entity_id,
            customer_id=customer_id, reason=reason,
            payload={"data": self.today.isoformat()} | payload,
        ))  # fmt: skip


def apply_events(session: Session, tenant: Tenant, events: list[DeliveryEvent], today: date,
                 now: datetime | None = None) -> DeliveryResult:  # fmt: skip
    """Registra gli eventi e ne applica gli effetti (idempotente), poi rimbalzi temporanei
    scaduti e allarme."""
    applier = DeliveryApplier(session, tenant, today)
    applier.apply(events)
    applier.expire_soft(now or datetime.now(UTC))
    applier.alarms()
    session.flush()
    return applier.result


def sync_delivery(session: Session, cfg: TenantConfig, tenant: Tenant, today: date,
                  source=None, now: datetime | None = None) -> DeliveryResult | None:  # fmt: skip
    """Legge dal servizio gli esiti dall'ultima lettura (con 2 giorni di margine) a oggi.
    None se l'azienda, su questa macchina, invia a Mailpit (nessun esito da leggere)."""
    source = source or events_source(cfg)
    if source is None:
        return None
    last = session.scalar(
        select(func.max(Event.payload["data"].astext)).where(
            Event.tenant_id == tenant.id, Event.event_type == "delivery_synced"
        )
    )
    live_from = cfg.messaging.delivery.live_from or today - timedelta(days=30)
    start = date.fromisoformat(last) - timedelta(days=2) if last else live_from
    start = max(start, today - timedelta(days=89))  # Brevo: al massimo 90 giorni
    result = apply_events(session, tenant, source.fetch(start, today), today, now)
    session.add(Event(tenant_id=tenant.id, actor_type=ActorType.SYSTEM, actor=ACTOR,
                      event_type="delivery_synced",
                      payload={"data": today.isoformat(), "dal": start.isoformat(),
                               **{k: v for k, v in result.counts.items()},
                               "non_collegati": result.unmatched}))  # fmt: skip
    session.flush()
    return result


@dataclass
class DeliveryWarnings:
    bounced: list[Message]  # respinti negli ultimi 30 giorni
    complaints: list[Hold]  # blocchi per spam ancora attivi
    alarms: list[str]  # allarmi dei rimbalzi degli ultimi giorni


def delivery_warnings(session: Session, tenant: Tenant, today: date) -> DeliveryWarnings:
    """Per la pagina Giornata: cosa del servizio di posta chiede l'attenzione di una persona."""
    since = (today - timedelta(days=30)).isoformat()
    bounced_ids = session.scalars(
        select(Event.entity_id).where(
            Event.tenant_id == tenant.id,
            Event.event_type == "delivery_event",
            Event.payload["esito"].astext.in_((HARD, BLOCKED)),
            Event.payload["data"].astext >= since,
        )
    ).all()
    bounced = session.scalars(
        select(Message)
        .where(Message.id.in_(set(bounced_ids)), Message.status == MessageStatus.BOUNCED)
        .order_by(Message.id)
    ).all()
    complaints = session.scalars(
        select(Hold).where(
            Hold.tenant_id == tenant.id,
            Hold.reason == HoldReason.SPAM_COMPLAINT,
            Hold.released_at.is_(None),
        )
    ).all()
    alarms = session.scalars(
        select(Event.reason).where(
            Event.tenant_id == tenant.id,
            Event.event_type == "bounce_rate_alarm",
            Event.payload["data"].astext >= (today - timedelta(days=ALARM_DAYS)).isoformat(),
        )
    ).all()
    return DeliveryWarnings(list(bounced), list(complaints), list(alarms))
