"""Uscita dei messaggi (Fase 8): ricontrollo e invio dei messaggi approvati.

Senza gli estratti conto aggiornati, o con movimenti importati e non ancora riconciliati,
non parte nulla, avvisi compresi (scenario T-04, `app/reconciliation/bank_data.py`): le azioni
restano approvate e, tolto il blocco, passano dai controlli qui sotto.

Prima di inviare, per ogni messaggio approvato in bozza:
1. calendario: giorni d'invio, festivi e periodi di pausa valgono anche qui (preavvisi e
   avvisi compresi); in un giorno non ammesso non parte nulla;
2. azione approvata da più di `send_max_delay_days` giorni lavorativi e non ancora inviata,
   per qualunque motivo (estratti, interruttore, giorni non d'invio, approvazione e invio in
   giorni diversi): torna in approvazione, una persona la rivede con i dati di oggi;
3. residui ricalcolati con tutti gli estratti importati: se una rata citata è stata pagata
   o ridotta, il messaggio non parte (l'azione è superata, il motore la ripropone con i
   nuovi importi);
4. per i solleciti: blocco, promessa, abbinamento in attesa o movimento in coda arrivati
   dopo l'approvazione fermano l'invio (stesse regole del motore);
5. pratica già a un livello superiore (un'azione di livello più alto approvata o eseguita):
   un sollecito di livello più basso non parte mai, è superato;
6. senza destinatario non si invia (resta da completare il contatto);
7. con un servizio reale (Brevo), i destinatari con un dominio riservato (.example...) o,
   nel primo periodo, fuori dalla lista ammessa fermano il messaggio, che resta approvato
   e viene registrato (`dispatch_recipient_refused`); sul database della demo un servizio
   reale è rifiutato (`app/sending/transport.py`).
Le messe in mora via PEC non partono da qui: si esportano in PDF e si inviano a mano.

Interruttore e limite di sicurezza (scenario T-17): con gli invii sospesi per l'azienda
(`pause_sending`, dalla dashboard o da comando) o per tutte (`SOLLECITO_INVII_SOSPESI` in .env)
non parte nulla. Se i messaggi del giorno superano il limite di `messaging.volume_guard`
(il triplo della media degli ultimi 30 giorni), l'invio si ferma finché una persona non
conferma (`confirmed_by`).

Un messaggio non parte mai due volte (RNF-02): prima della consegna è segnato «in invio» e
salvato; dopo la consegna diventa «inviato» e si salva di nuovo. Se il processo si interrompe
nel mezzo, il messaggio resta «in invio»: al giro dopo non si rimanda, una persona verifica se
è partito (`resolve_sending`). Un errore di connessione (nulla consegnato) lo rimette in bozza.
Anche con due invii nello stesso momento (due operatori, il comando e il pulsante): il passaggio
da bozza a «in invio» è una sola UPDATE condizionata, e consegna solo chi la vince (`claim`).
"""

import os
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import clock
from app.config import TenantConfig
from app.dunning.engine import EFFECTIVE, DunningEngine, discard_message
from app.messaging.pdf import Attachment, find_original, invoice_pdf
from app.messaging.templates import load_language
from app.models import (
    Customer,
    DunningAction,
    DunningActionItem,
    DunningCase,
    Event,
    Installment,
    Invoice,
    Message,
    SourceFile,
    Tenant,
)
from app.models.enums import (
    CREDIT_NOTE_TYPES,
    ActionKind,
    ActionStatus,
    ActorType,
    MessageChannel,
    MessageStatus,
)
from app.receivables.aging import installment_lines
from app.receivables.calendar import get_calendar
from app.reconciliation.bank_data import bank_data_problem
from app.sending.transport import (
    RecipientRefused,
    Sender,
    SendError,
    build_email,
    for_tenant,
)

ACTOR = "outbox"
PAUSE_ENV = "SOLLECITO_INVII_SOSPESI"  # interruttore generale (tutte le aziende)


@dataclass
class DispatchResult:
    day: date
    sent: Counter[str | None] = field(default_factory=Counter)  # per modello (template)
    superseded: Counter[str] = field(default_factory=Counter)  # per motivo
    skipped: Counter[str] = field(default_factory=Counter)  # per motivo
    returned: int = 0  # tornate in approvazione dopo il blocco degli estratti
    unverified: list[Message] = field(default_factory=list)  # messaggi «in invio» da verificare
    volume_blocked: bool = False  # volume anomalo: serve la conferma di una persona
    not_allowed: str | None = None  # motivo per cui oggi non si invia nulla
    error: str | None = None


def send_day_problem(cfg: TenantConfig, day: date) -> str | None:
    dc = cfg.dunning
    if dc.in_quiet_period(day):
        return "periodo di pausa"
    cal = get_calendar("IT", cfg.scheduling.holidays_subdivision)
    if dc.skip_holidays and not cal.is_business_day(day):
        return "festivo o fine settimana"
    if day.weekday() not in dc.send_days:
        return "giorno non d'invio"
    return None


def current_time() -> datetime:
    """L'ora di Roma (nei test fissata a mezzogiorno: tests/conftest.py)."""
    return clock.now()


def simulated_day() -> bool:
    """Data simulata (`SOLLECITO_OGGI`: demo e video): l'ora della macchina non conta."""
    return bool(os.environ.get("SOLLECITO_OGGI"))


def window_problem(cfg: TenantConfig, now: datetime) -> str | None:
    """Fuori dalla finestra d'invio dell'azienda (`messaging.send_window`, ore di Roma)."""
    if simulated_day():
        return None
    start, end = cfg.messaging.send_window
    if start <= now.astimezone(clock.ROME).time() < end:
        return None
    return f"fuori dalla finestra d'invio ({start:%H:%M}-{end:%H:%M})"


class Outbox:
    def __init__(self, session: Session, cfg: TenantConfig, tenant: Tenant, sender: Sender):
        sender = for_tenant(sender, cfg)
        if getattr(sender, "real", False) and demo_database(session):
            raise SendError("database della demo: si invia solo a Mailpit")
        self.session, self.cfg, self.tenant, self.sender = session, cfg, tenant, sender

    def candidates(self, only: set[int] | None = None) -> list[tuple[DunningAction, Message]]:
        """Azioni approvate con l'email in bozza; `only`: solo queste azioni."""
        rows = [
            (a, m)
            for a, m in self.session.execute(
                select(DunningAction, Message)
                .join(
                    Message,
                    (Message.tenant_id == DunningAction.tenant_id)
                    & (Message.id == DunningAction.message_id),
                )
                .where(
                    DunningAction.tenant_id == self.tenant.id,
                    DunningAction.status == ActionStatus.APPROVED,
                    DunningAction.kind != ActionKind.TASK,
                    Message.status == MessageStatus.DRAFT,
                    Message.channel == MessageChannel.EMAIL,
                )
                .order_by(DunningAction.planned_on, DunningAction.id)
            )
        ]
        return rows if only is None else [(a, m) for a, m in rows if a.id in only]

    def dispatch(self, today: date, confirmed_by: str | None = None,
                 only: set[int] | None = None) -> DispatchResult:  # fmt: skip
        """`confirmed_by`: chi conferma l'invio di un volume oltre il limite di sicurezza.
        `only`: invia solo queste azioni (un sollecito dalla sua scheda), con gli stessi
        controlli di tutti gli altri."""
        result = DispatchResult(today)
        paused = pause_reason(self.session, self.tenant)
        if paused:
            result.not_allowed = paused
            return result
        bank = bank_data_problem(self.session, self.cfg, self.tenant, today)
        if bank:
            result.not_allowed = f"estratti conto non aggiornati: {bank}"
            self.blocked(today, bank)
            return result
        result.unverified = unverified_sends(self.session, self.tenant)
        candidates = self.candidates(only)
        volume = self.volume_problem(today, len(candidates))
        if volume and not confirmed_by:
            result.not_allowed, result.volume_blocked = volume, True
            self._event("dispatch_volume_blocked", None, None, None, volume,
                        {"data": today.isoformat(), "messaggi": len(candidates)})  # fmt: skip
            self.session.flush()
            return result
        if volume:
            payload = {"data": today.isoformat(), "messaggi": len(candidates)}
            self.session.add(Event(tenant_id=self.tenant.id, actor_type=ActorType.USER,
                                   actor=confirmed_by, event_type="dispatch_volume_confirmed",
                                   reason=volume, payload=payload))  # fmt: skip
        engine = DunningEngine(self.session, self.cfg, self.tenant, today)
        problem = send_day_problem(self.cfg, today) or window_problem(self.cfg, current_time())
        result.not_allowed = problem
        limit = self.cfg.messaging.send_max_delay_days
        for action, msg in candidates:
            waited = self.business_days(action.decided_on or action.planned_on, today)
            if waited > limit:
                self.back_to_approval(action, today, waited, result)
                continue
            if problem:
                continue
            reason = self.recheck(action, engine, today)
            if reason:
                self.supersede(action, today, reason, result)
                continue
            if not msg.to_addresses:
                result.skipped["senza destinatario"] += 1
                continue
            refused = self.refusal(msg)
            if refused:
                self.refuse(action, msg, today, refused, result)
                continue
            try:
                if not self.send(action, msg, today):
                    result.skipped["già preso da un altro invio"] += 1
                    continue
            except RecipientRefused as exc:  # ricontrollo del trasporto, stesso esito
                self.refuse(action, msg, today, str(exc), result)
                continue
            except SendError as exc:
                result.error = str(exc)
                break  # server non raggiungibile: inutile insistere con gli altri
            result.sent[action.template] += 1
        self.session.flush()
        return result

    # --- limite di sicurezza -------------------------------------------------------------

    def volume_problem(self, today: date, count: int) -> str | None:
        """Messaggi di oggi oltre `factor` volte la media per giorno d'invio della finestra."""
        guard = self.cfg.messaging.volume_guard
        if count <= guard.min_messages:
            return None
        start = today - timedelta(days=guard.window_days)
        sent = (
            self.session.scalar(
                select(func.count(Event.id)).where(
                    Event.tenant_id == self.tenant.id,
                    Event.event_type == "message_sent",
                    Event.payload["data"].astext >= start.isoformat(),
                    Event.payload["data"].astext < today.isoformat(),
                )
            )
            or 0
        )  # un conteggio: mai None
        days = sum(
            send_day_problem(self.cfg, start + timedelta(days=i)) is None
            for i in range(guard.window_days)
        )
        average = sent / max(days, 1)
        if count <= guard.factor * average:
            return None
        return (
            f"volume anomalo: {count} messaggi oggi contro una media di {average:.1f} al giorno "
            f"negli ultimi {guard.window_days} giorni: serve la conferma di una persona"
        )

    # --- estratti non aggiornati ---------------------------------------------------------

    def blocked(self, today: date, reason: str) -> None:
        """Registra il blocco nel registro, una volta al giorno."""
        already = self.session.scalar(
            select(func.count(Event.id)).where(
                Event.tenant_id == self.tenant.id,
                Event.event_type == "dispatch_blocked",
                Event.payload["data"].astext == today.isoformat(),
            )
        )
        if not already:
            self._event("dispatch_blocked", None, None, None, reason,
                        {"data": today.isoformat()})  # fmt: skip
            self.session.flush()

    def business_days(self, start: date, end: date) -> int:
        """Giorni lavorativi dopo `start` fino a `end` compreso."""
        cal = get_calendar("IT", self.cfg.scheduling.holidays_subdivision)
        days, d = 0, start
        while d < end:
            d += timedelta(days=1)
            days += cal.is_business_day(d)
        return days

    def back_to_approval(self, action: DunningAction, today: date, waited: int,
                         result: DispatchResult) -> None:  # fmt: skip
        """Approvata e non inviata da troppo: torna da una persona, che la rivede con i dati
        di oggi."""
        reason = f"non inviata entro {waited} giorni lavorativi dall'approvazione"
        other = action.dunning_case_id and self.session.scalar(
            select(DunningAction.id).where(
                DunningAction.tenant_id == self.tenant.id,
                DunningAction.dunning_case_id == action.dunning_case_id,
                DunningAction.status == ActionStatus.PENDING_APPROVAL,
            )
        )
        if other:  # c'è già una proposta più recente per la pratica
            self.supersede(action, today, reason, result)
            return
        action.status = ActionStatus.PENDING_APPROVAL
        action.requires_approval = True
        action.decided_by = action.decided_on = None
        action.decision_note = reason
        self.session.flush()
        result.returned += 1
        self._event("dunning_action_returned", "dunning_action", action.id,
                    action.customer_id, reason, {"data": today.isoformat()})  # fmt: skip

    # --- controlli -----------------------------------------------------------------------

    def recheck(self, action: DunningAction, engine: DunningEngine, today: date) -> str | None:
        higher = self.higher_level(action, engine)
        if higher:
            return f"pratica già a un livello superiore ({higher})"
        items = list(
            self.session.scalars(
                select(DunningActionItem).where(
                    DunningActionItem.tenant_id == self.tenant.id,
                    DunningActionItem.action_id == action.id,
                )
            )
        )
        if items:
            now = {
                x.installment_id: x.residual
                for x in installment_lines(
                    self.session, self.cfg, self.tenant.id, today,
                    customer_id=action.customer_id,
                )
            }  # fmt: skip
            if any(now.get(i.installment_id) != i.residual for i in items):
                return "residuo cambiato prima dell'invio"
        if action.kind != ActionKind.MESSAGE:
            return None
        blocker = engine.blocker_for(action.customer_id)
        if blocker:
            return f"{blocker[1]} (prima dell'invio)"
        held = engine.held_invoices()
        if held and items:
            invoice_ids = set(
                self.session.scalars(
                    select(Installment.invoice_id).where(
                        Installment.id.in_([i.installment_id for i in items])
                    )
                )
            )
            if invoice_ids & held:
                return "fattura bloccata prima dell'invio"
        return None

    def higher_level(self, action: DunningAction, engine: DunningEngine) -> str | None:
        """Livello più alto di questo già approvato o eseguito nella stessa pratica."""
        if action.dunning_case_id is None or action.level not in engine.levels:
            return None
        mine = engine.levels[action.level]
        others = self.session.scalars(
            select(DunningAction.level).where(
                DunningAction.tenant_id == self.tenant.id,
                DunningAction.dunning_case_id == action.dunning_case_id,
                DunningAction.id != action.id,
                DunningAction.status.in_(EFFECTIVE),
            )
        )
        above = [lv for lv in others if engine.levels.get(lv, -1) > mine]
        return max(above, key=lambda lv: engine.levels.get(lv, -1)) if above else None

    def supersede(self, action: DunningAction, today: date, reason: str,
                  result: DispatchResult) -> None:  # fmt: skip
        action.status = ActionStatus.SUPERSEDED
        action.decided_by, action.decided_on, action.decision_note = ACTOR, today, reason
        discard_message(self.session, action)
        if action.dunning_case_id:
            # Il livello raggiunto è quello dell'ultima azione ancora valida.
            case = self.session.get_one(DunningCase, action.dunning_case_id)  # chiave esterna
            last = self.session.scalar(
                select(DunningAction.level)
                .where(
                    DunningAction.tenant_id == self.tenant.id,
                    DunningAction.dunning_case_id == case.id,
                    DunningAction.kind == ActionKind.MESSAGE,
                    DunningAction.status.in_(EFFECTIVE),
                    DunningAction.id != action.id,
                )
                .order_by(DunningAction.id.desc())
                .limit(1)
            )
            if action.kind == ActionKind.MESSAGE:
                case.current_level = last
        self.session.flush()
        result.superseded[reason.split(" (")[0]] += 1
        self._event("dunning_action_superseded", "dunning_action", action.id,
                    action.customer_id, reason, {"data": today.isoformat()})  # fmt: skip

    # --- destinatari non ammessi dal servizio reale ---------------------------------------

    def refusal(self, msg: Message) -> str | None:
        check = getattr(self.sender, "refusal", None)
        addresses = [a.lower() for a in (*msg.to_addresses, *(msg.cc_addresses or ()))]
        return check(addresses) if check else None

    def refuse(self, action: DunningAction, msg: Message, today: date, reason: str,
               result: DispatchResult) -> None:  # fmt: skip
        """Il messaggio non parte e resta approvato: lo si registra (una volta al giorno);
        oltre `send_max_delay_days` torna in approvazione come gli altri."""
        result.skipped["destinatario non ammesso"] += 1
        already = self.session.scalar(
            select(func.count(Event.id)).where(
                Event.tenant_id == self.tenant.id,
                Event.event_type == "dispatch_recipient_refused",
                Event.entity_id == msg.id,
                Event.payload["data"].astext == today.isoformat(),
            )
        )
        if not already:
            self._event("dispatch_recipient_refused", "message", msg.id, action.customer_id,
                        reason, {"data": today.isoformat(), "azione": action.id})  # fmt: skip
            self.session.flush()

    # --- invio ---------------------------------------------------------------------------

    def attachments(self, action: DunningAction, msg: Message) -> list[Attachment]:
        if not msg.attachments:
            return []
        customer = self.session.get_one(Customer, action.customer_id)  # chiave esterna
        lang = load_language(self.cfg.slug, (msg.generation or {})["lingua"])
        out = []
        for ref in msg.attachments:
            invoice = self.session.scalar(
                select(Invoice).where(
                    Invoice.tenant_id == self.tenant.id,
                    Invoice.customer_id == customer.id,
                    Invoice.number == ref["fattura"],
                    Invoice.document_type.not_in(CREDIT_NOTE_TYPES),
                )
            )
            if invoice is None:
                continue
            installments = list(
                self.session.scalars(
                    select(Installment)
                    .where(Installment.invoice_id == invoice.id)
                    .order_by(Installment.seq)
                )
            )
            source = (
                self.session.get(SourceFile, invoice.source_file_id)
                if invoice.source_file_id
                else None
            )
            original = find_original(self.cfg, source, invoice.number)
            out.append(invoice_pdf(self.cfg, lang, invoice, installments, customer, original))
        return out

    def claim(self, msg: Message, message_id: str) -> bool:
        """Da bozza a «in invio», salvato, solo se il messaggio è ancora in bozza.

        Una sola UPDATE condizionata: se due invii partono insieme, la seconda aspetta che la
        prima sia salvata, poi non trova più la bozza e non tocca nulla. Così consegna uno
        solo. Se il processo cade dopo la consegna, al giro dopo il messaggio non è più tra
        quelli da inviare."""
        claimed = self.session.execute(
            update(Message)
            .where(
                Message.tenant_id == self.tenant.id,
                Message.id == msg.id,
                Message.status == MessageStatus.DRAFT,
            )
            .values(status=MessageStatus.SENDING, internet_message_id=message_id)
            .returning(Message.id)
        ).first()
        self.session.commit()
        return claimed is not None

    def send(self, action: DunningAction, msg: Message, today: date) -> bool:
        """Consegna il messaggio; False se un altro invio l'ha già preso."""
        email = build_email(self.cfg, msg, self.attachments(action, msg))
        if not self.claim(msg, email["Message-ID"].strip("<>")):
            return False
        try:
            sent = self.sender.send(email)
        except SendError:
            msg.status = MessageStatus.DRAFT  # nulla consegnato: si riproverà
            self.session.commit()
            raise
        msg.status = MessageStatus.SENT
        msg.sent_at = datetime.now(UTC)
        msg.from_address = self.cfg.messaging.from_address
        msg.internet_message_id = sent.message_id.strip("<>")
        msg.provider_message_id = sent.provider_id
        action.status = ActionStatus.DONE
        self.session.flush()
        self._event("message_sent", "message", msg.id, action.customer_id, None,
                    {"data": today.isoformat(), "azione": action.id,
                     "modello": action.template, "destinatari": len(msg.to_addresses),
                     "allegati": len(email.get_payload()) - 1
                     if email.is_multipart() else 0})  # fmt: skip
        self.session.commit()
        return True

    def _event(self, event_type: str, entity_type: str | None, entity_id: int | None,
               customer_id: int | None, reason: str | None,
               payload: dict[str, Any]) -> None:  # fmt: skip
        self.session.add(
            Event(
                tenant_id=self.tenant.id,
                actor_type=ActorType.SYSTEM,
                actor=ACTOR,
                event_type=event_type,
                entity_type=entity_type,
                entity_id=entity_id,
                customer_id=customer_id,
                reason=reason,
                payload=payload,
            )
        )


def demo_database(session: Session) -> bool:
    """Sessione sul database della demo (nome *_demo): lì si invia solo a Mailpit."""
    name = session.get_bind().engine.url.database or ""  # Engine e Connection hanno .engine
    return name.endswith("_demo")


def mark_sent_manually(
    session: Session, tenant: Tenant, action: DunningAction, who: str, on: date
) -> Message:
    """Messa in mora inviata a mano via PEC: la si registra come eseguita."""
    if action.channel != MessageChannel.PEC:
        raise SendError(f"azione {action.id}: solo le PEC si registrano a mano")
    if action.status != ActionStatus.APPROVED or action.message_id is None:
        raise SendError(f"azione {action.id}: serve un'azione approvata con il messaggio")
    msg = session.get_one(Message, action.message_id)  # controllato qui sopra
    msg.status, msg.sent_at = MessageStatus.SENT, datetime.now(UTC)
    action.status = ActionStatus.DONE
    session.add(
        Event(
            tenant_id=tenant.id,
            actor_type=ActorType.USER,
            actor=who,
            event_type="message_sent_manually",
            entity_type="message",
            entity_id=msg.id,
            customer_id=action.customer_id,
            payload={"data": on.isoformat(), "azione": action.id, "canale": "pec"},
        )
    )
    session.flush()
    return msg


def unverified_sends(session: Session, tenant: Tenant) -> list[Message]:
    """Messaggi rimasti «in invio»: il processo si è interrotto durante la consegna."""
    return list(
        session.scalars(
            select(Message)
            .where(Message.tenant_id == tenant.id, Message.status == MessageStatus.SENDING)
            .order_by(Message.id)
        )
    )


def resolve_sending(
    session: Session, tenant: Tenant, message_id: int, who: str, *, sent: bool, on: date
) -> Message:
    """Una persona ha verificato (casella inviata, servizio di posta) se il messaggio è
    partito: sì -> inviato; no -> torna in bozza e parte al prossimo invio, dopo i controlli."""
    if not who:
        raise SendError("serve il nome di chi ha verificato")
    msg = session.get(Message, message_id)
    if msg is None or msg.tenant_id != tenant.id or msg.status != MessageStatus.SENDING:
        raise SendError(f"messaggio {message_id}: nessun invio da verificare")
    action = session.scalar(
        select(DunningAction).where(
            DunningAction.tenant_id == tenant.id, DunningAction.message_id == msg.id
        )
    )
    if sent:
        msg.status, msg.sent_at = MessageStatus.SENT, datetime.now(UTC)
        if action is not None:
            action.status = ActionStatus.DONE
    else:
        msg.status = MessageStatus.DRAFT
    session.add(
        Event(
            tenant_id=tenant.id,
            actor_type=ActorType.USER,
            actor=who,
            event_type="message_send_verified",
            entity_type="message",
            entity_id=msg.id,
            customer_id=action.customer_id if action else None,
            payload={"data": on.isoformat(), "partito": sent},
        )
    )
    session.flush()
    return msg


# --- interruttore degli invii ------------------------------------------------------------


def sending_paused(session: Session, tenant: Tenant) -> Event | None:
    """Evento con cui sono stati sospesi gli invii dell'azienda, se sono ancora sospesi."""
    last = session.scalars(
        select(Event)
        .where(
            Event.tenant_id == tenant.id,
            Event.event_type.in_(("sending_paused", "sending_resumed")),
        )
        .order_by(Event.id.desc())
        .limit(1)
    ).first()
    return last if last is not None and last.event_type == "sending_paused" else None


def pause_reason(session: Session, tenant: Tenant) -> str | None:
    if os.environ.get(PAUSE_ENV, "").strip() not in ("", "0"):
        return f"invii sospesi per tutte le aziende ({PAUSE_ENV} in .env)"
    paused = sending_paused(session, tenant)
    if paused is None:
        return None
    return f"invii sospesi da {paused.actor} il {paused.payload['data']}" + (
        f": {paused.reason}" if paused.reason else ""
    )


def _switch(session: Session, tenant: Tenant, who: str, event_type: str, reason: str | None,
            on: date) -> None:  # fmt: skip
    if not who:
        raise SendError("serve il nome di chi decide")
    session.add(Event(tenant_id=tenant.id, actor_type=ActorType.USER, actor=who,
                      event_type=event_type, reason=reason or None,
                      payload={"data": on.isoformat()}))  # fmt: skip
    session.flush()


def pause_sending(session: Session, tenant: Tenant, who: str, reason: str, on: date) -> None:
    """Interruttore dell'azienda: da qui in poi non parte nulla finché non si riprende."""
    if sending_paused(session, tenant) is None:
        _switch(session, tenant, who, "sending_paused", reason, on)


def resume_sending(session: Session, tenant: Tenant, who: str, on: date) -> None:
    if sending_paused(session, tenant) is not None:
        _switch(session, tenant, who, "sending_resumed", None, on)
