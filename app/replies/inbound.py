"""Ricezione delle risposte dei clienti (Fase 8).

Tutte le strade (webhook di Mailpit, webhook generico JSON, comando `ricevi`) arrivano a
`ingest_raw`: l'email grezza viene letta con la libreria standard e:
- scartata se è una nostra email (Mailpit cattura anche quelle in uscita) o se non è
  indirizzata al dominio delle risposte di un'azienda configurata;
- scartata se già ricevuta (stesso Message-ID);
- collegata, nell'ordine, per indirizzo di risposta (`pratica-<id>-<codice>@`, cercato tale e
  quale tra i messaggi inviati: un indirizzo inventato non collega nulla), per
  In-Reply-To / References verso un nostro messaggio inviato, per mittente uguale a un
  referente noto; altrimenti resta senza cliente, da smistare a mano;
- salvata come messaggio in entrata (`received`), da classificare (Fase 9), con l'esito della
  verifica del mittente (SPF, DKIM, DMARC: `app/replies/sender_auth.py`).

Il testo dei clienti è dato NON fidato: si salva e si mostra, non se ne segue nulla.
Una copia viene inoltrata all'amministrazione se configurato (`forward_replies_to`).
"""

import json
import logging
import os
import re
import urllib.request
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, make_msgid, parseaddr

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import CONFIG_DIR, ConfigError, TenantConfig, load_tenant_config
from app.db import bind_tenant
from app.models import Contact, DunningCase, Event, Message, Tenant
from app.models.enums import (
    ActorType,
    CaseStatus,
    MessageChannel,
    MessageDirection,
    MessageStatus,
)
from app.replies import sender_auth
from app.sending.transport import Sender, SendError, for_tenant

log = logging.getLogger(__name__)

ACTOR = "inbound"
MAX_BODY_CHARS = 100_000


@dataclass(frozen=True)
class InboundResult:
    outcome: str  # salvata / ignorata / duplicata / da_riprovare (non salvata, va rimandata)
    reason: str = ""
    message_id: int | None = None
    link: str | None = None  # come è stata collegata (indirizzo, risposta, mittente, dominio)
    customer_id: int | None = None
    case_id: int | None = None


# --- azienda destinataria ----------------------------------------------------------------


def _load_configs() -> tuple[tuple[TenantConfig, ...], tuple[str, ...]]:
    """(aziende configurate, file non validi). Si leggono a ogni email, così una modifica
    vale subito (i file non cambiati non si rileggono: `load_tenant_config`). Un file non
    valido si salta e si segnala nel log: non deve fermare le risposte delle altre aziende."""
    configs, broken = [], []
    for path in sorted(CONFIG_DIR.glob("*.yaml")):
        try:
            configs.append(load_tenant_config(path.stem, CONFIG_DIR))
        except ConfigError:
            broken.append(path.name)
            log.exception("configurazione %s non valida: le sue risposte non si ricevono",
                          path.name)  # fmt: skip
    return tuple(configs), tuple(broken)


def _configs() -> tuple[TenantConfig, ...]:
    return _load_configs()[0]


class ConfigUnavailable(Exception):
    """Nessuna azienda corrisponde, ma un file non è valido: l'email potrebbe essere sua."""


def tenant_config_for(addresses: list[str]) -> TenantConfig | None:
    domains = {a.rpartition("@")[2].lower() for a in addresses}
    configs, broken = _load_configs()
    for cfg in configs:
        if cfg.messaging.reply_to and cfg.messaging.reply_domain in domains:
            return cfg
    if broken:
        raise ConfigUnavailable(", ".join(broken))
    return None


# --- lettura dell'email ------------------------------------------------------------------


def _addresses(email, *headers: str) -> list[str]:
    values = [str(v) for h in headers for v in email.get_all(h, [])]
    return [a.lower() for _, a in getaddresses(values) if a]


def _ids(value: str | None) -> list[str]:
    return re.findall(r"<([^>]+)>", value or "")


def _bodies(email) -> tuple[str, str | None]:
    plain = email.get_body(preferencelist=("plain",))
    html = email.get_body(preferencelist=("html",))
    html_text = html.get_content() if html is not None else None
    if plain is not None:
        text = plain.get_content()
    elif html_text:
        text = re.sub(r"<[^>]+>", " ", html_text)
        text = re.sub(r"[ \t]+", " ", text)
    else:
        text = ""
    return text[:MAX_BODY_CHARS], (html_text[:MAX_BODY_CHARS] if html_text else None)


# --- collegamento ------------------------------------------------------------------------

# Domini di posta pubblici: li usano persone di aziende diverse, non identificano un cliente.
PUBLIC_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "libero.it", "virgilio.it", "alice.it", "tim.it",
    "tin.it", "tiscali.it", "fastwebnet.it", "email.it", "inwind.it", "outlook.com",
    "outlook.it", "hotmail.com", "hotmail.it", "live.com", "live.it", "msn.com", "yahoo.com",
    "yahoo.it", "icloud.com", "me.com", "gmx.com", "gmx.de", "web.de", "pec.it",
    "legalmail.it", "postecert.it", "arubapec.it", "registerpec.it",
})  # fmt: skip


def _link(session: Session, cfg: TenantConfig, tenant: Tenant, recipients: list[str],
          in_reply: list[str], sender: str):  # fmt: skip
    """(cliente, pratica, contatto, modo) per la risposta."""
    domain = cfg.messaging.reply_domain
    for address in recipients:
        if address.rpartition("@")[2] != domain:
            continue
        sent = session.scalars(
            select(Message)
            .where(
                Message.tenant_id == tenant.id,
                Message.direction == MessageDirection.OUTBOUND,
                func.lower(Message.reply_to) == address,
                Message.customer_id.is_not(None),
            )
            .order_by(Message.id.desc())
            .limit(1)
        ).first()
        if sent:
            return sent.customer_id, sent.dunning_case_id, "indirizzo"
    if in_reply:
        original = session.scalar(
            select(Message).where(
                Message.tenant_id == tenant.id,
                Message.direction == MessageDirection.OUTBOUND,
                Message.internet_message_id.in_(in_reply),
            )
        )
        if original:
            return original.customer_id, original.dunning_case_id, "risposta"
    customers = set(
        session.scalars(
            select(Contact.customer_id).where(
                Contact.tenant_id == tenant.id, Contact.email == sender
            )
        )
    )
    if len(customers) == 1:
        return customers.pop(), None, "mittente"
    # Stesso dominio dei referenti di un solo cliente (non un dominio di posta pubblica):
    # si collega e si classifica, ma senza effetti automatici (mittente non tra i referenti).
    host = sender.rpartition("@")[2]
    if host and host not in PUBLIC_DOMAINS:
        customers = set(
            session.scalars(
                select(Contact.customer_id).where(
                    Contact.tenant_id == tenant.id,
                    # il dominio viene dal mittente (non fidato): % e _ sono lettere
                    Contact.email.endswith(f"@{host}", autoescape=True),
                )
            )
        )
        if len(customers) == 1:
            return customers.pop(), None, "dominio"
    return None, None, None


def ingest_raw(session: Session, raw: bytes, sender: Sender | None = None,
               json_auth: dict | None = None) -> InboundResult:  # fmt: skip
    """`json_auth`: i verdetti del webhook JSON (spf, dkim, dmarc); senza, la verifica del
    mittente si legge dall'intestazione Authentication-Results del nostro servizio."""
    email = message_from_bytes(raw, policy=policy.default)
    from_address = parseaddr(str(email.get("From", "")))[1].lower()
    recipients = _addresses(email, "To", "Cc", "Delivered-To", "X-Original-To")
    try:
        cfg = tenant_config_for(recipients)
    except ConfigUnavailable as exc:
        # Non si scarta: col webhook il servizio di posta non la rimanderebbe più (503,
        # riprova); con Mailpit si rilegge al giro dopo. Niente salvato, niente da annullare.
        return InboundResult("da_riprovare", f"configurazione non valida: {exc}")
    if cfg is None:
        return InboundResult("ignorata", "non indirizzata al dominio delle risposte")
    if from_address == cfg.messaging.from_address.lower():
        return InboundResult("ignorata", "email inviata da noi")
    tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
    if tenant is None:
        return InboundResult("ignorata", f"azienda {cfg.slug} non presente")
    bind_tenant(session, tenant.id)
    message_id = (_ids(str(email.get("Message-ID", ""))) or [None])[0]
    if message_id:
        existing = session.scalar(
            select(Message.id).where(
                Message.tenant_id == tenant.id,
                Message.direction == MessageDirection.INBOUND,
                Message.internet_message_id == message_id,
            )
        )
        if existing:
            return InboundResult("duplicata", message_id=existing)
    in_reply = _ids(str(email.get("In-Reply-To", ""))) + _ids(str(email.get("References", "")))
    customer_id, case_id, how = _link(session, cfg, tenant, recipients, in_reply, from_address)
    if customer_id and case_id is None:
        # Riconosciuto il cliente ma non la pratica: la sua pratica aperta, se c'è.
        case_id = session.scalar(
            select(DunningCase.id).where(
                DunningCase.tenant_id == tenant.id,
                DunningCase.customer_id == customer_id,
                DunningCase.status == CaseStatus.OPEN,
            )
        )
    contact_id = None
    if customer_id:
        contact_id = session.scalar(
            select(Contact.id)
            .where(
                Contact.tenant_id == tenant.id,
                Contact.customer_id == customer_id,
                Contact.email == from_address,
            )
            .limit(1)
        )
    if json_auth is not None:
        authenticated = sender_auth.from_json(json_auth, from_address)
    else:
        authenticated = sender_auth.from_email(
            email, from_address, cfg.messaging.inbound_authserv_id
        )
    text, html = _bodies(email)
    files = [
        {"nome": part.get_filename(), "tipo": part.get_content_type()}
        for part in email.iter_attachments()
    ]
    msg = Message(
        tenant_id=tenant.id,
        customer_id=customer_id,
        contact_id=contact_id,
        dunning_case_id=case_id,
        direction=MessageDirection.INBOUND,
        channel=MessageChannel.EMAIL,
        status=MessageStatus.RECEIVED,
        from_address=from_address,
        to_addresses=[a for a in _addresses(email, "To")],
        cc_addresses=_addresses(email, "Cc"),
        subject=str(email.get("Subject", ""))[:1000],
        body_text=text,
        body_html=html,
        internet_message_id=message_id,
        in_reply_to=in_reply[0] if in_reply else None,
        received_at=datetime.now(UTC),
        attachments=files,
        sender_authenticated=authenticated,
    )
    try:
        with session.begin_nested():
            session.add(msg)
            session.flush()
    except IntegrityError:  # salvata nello stesso istante da un'altra strada
        return InboundResult("duplicata")
    session.add(
        Event(
            tenant_id=tenant.id,
            actor_type=ActorType.SYSTEM,
            actor=ACTOR,
            event_type="message_received",
            entity_type="message",
            entity_id=msg.id,
            customer_id=customer_id,
            reason=how or "non collegata",
            payload={
                "collegamento": how,
                "pratica": case_id,
                "allegati": len(files),
                "mittente_autenticato": authenticated,
            },
        )
    )
    session.flush()
    if sender is not None and cfg.messaging.forward_replies_to:
        try:
            for_tenant(sender, cfg).send(_forward(cfg, msg, how))
        except SendError:  # la risposta è salvata comunque; la copia si guarda dalla coda
            log.warning("copia della risposta %s non inoltrata", msg.id, exc_info=True)
    return InboundResult("salvata", message_id=msg.id, link=how, customer_id=customer_id,
                         case_id=case_id)  # fmt: skip


def _forward(cfg: TenantConfig, msg: Message, how: str | None) -> EmailMessage:
    mc = cfg.messaging
    email = EmailMessage()
    email["From"] = formataddr((mc.from_name, mc.from_address))
    email["To"] = mc.forward_replies_to
    email["Subject"] = f"[Risposta cliente] {msg.subject}"
    email["Message-ID"] = make_msgid(idstring=f"inoltro-{msg.id}",
                                     domain=mc.from_address.rpartition("@")[2])  # fmt: skip
    where = (
        f"pratica {msg.dunning_case_id}" if msg.dunning_case_id
        else f"cliente {msg.customer_id}" if msg.customer_id
        else "NON collegata: da smistare a mano"
    )  # fmt: skip
    email.set_content(
        f"Risposta ricevuta da {msg.from_address}, {where} (collegamento: {how or '-'}).\n"
        "Testo scritto dal cliente, riportato senza modifiche:\n\n"
        f"{'-' * 60}\n{msg.body_text}"
    )
    return email


def email_from_json(data: dict) -> bytes:
    """Webhook generico: JSON normalizzato -> email grezza (stessa strada di Mailpit).

    I verdetti sul mittente (`spf`, `dkim`, `dmarc`, `dkim_domain`, `spf_domain`) non entrano
    nell'email: si passano a parte a `ingest_raw` (`json_auth`)."""
    email = EmailMessage()
    email["From"] = str(data["from"])
    email["To"] = ", ".join(data.get("to") or [])
    if data.get("cc"):
        email["Cc"] = ", ".join(data["cc"])
    email["Subject"] = str(data.get("subject", ""))
    if data.get("message_id"):
        email["Message-ID"] = f"<{str(data['message_id']).strip('<>')}>"
    if data.get("in_reply_to"):
        email["In-Reply-To"] = f"<{str(data['in_reply_to']).strip('<>')}>"
    email.set_content(str(data.get("text", "")))
    if data.get("html"):
        email.add_alternative(str(data["html"]), subtype="html")
    return bytes(email)


# --- Mailpit -----------------------------------------------------------------------------


def mailpit_api() -> str:
    url = os.environ.get("MAILPIT_API", "http://127.0.0.1:8025")
    host = urllib.request.urlparse(url).hostname
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"MAILPIT_API {url!r} non locale")
    return url.rstrip("/")


def mailpit_raw(mailpit_id: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", mailpit_id):
        raise ValueError("id Mailpit non valido")
    with urllib.request.urlopen(f"{mailpit_api()}/api/v1/message/{mailpit_id}/raw",
                                timeout=10) as r:  # fmt: skip
        return r.read()


def mailpit_list(limit: int = 500) -> list[dict]:
    with urllib.request.urlopen(f"{mailpit_api()}/api/v1/messages?limit={limit}",
                                timeout=10) as r:  # fmt: skip
        return json.load(r).get("messages", [])


def sync_mailpit(session: Session, sender: Sender | None = None, limit: int = 200) -> Counter:
    """Registra le risposte presenti in Mailpit e non ancora salvate (idempotente).

    Il webhook di Mailpit è un avviso "per quanto possibile": con più email in pochi
    istanti alcune notifiche non partono (verificato: 6 email in un secondo, 0 webhook).
    Per questo ogni webhook, e il comando `ricevi`, recuperano tutto ciò che manca.
    """
    results: Counter = Counter()
    for summary in mailpit_list(limit):
        recipients = [a.get("Address", "") for a in summary.get("To") or []]
        try:
            cfg = tenant_config_for(recipients)
        except ConfigUnavailable as exc:  # resta in Mailpit: si riprova al giro dopo
            results[("da_riprovare", f"configurazione non valida: {exc}")] += 1
            continue
        if cfg is None:
            continue
        known = session.scalar(
            select(Message.id)
            .where(
                Message.direction == MessageDirection.INBOUND,
                Message.internet_message_id == summary.get("MessageID"),
            )
            .limit(1)
        )
        if known:
            results[("duplicata", "-")] += 1
            continue
        r = ingest_raw(session, mailpit_raw(summary["ID"]), sender)
        results[(r.outcome, r.link or r.reason or "-")] += 1
    return results
