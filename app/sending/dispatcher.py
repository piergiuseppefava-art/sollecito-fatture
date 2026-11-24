"""Uscita dei messaggi (Fase 8): ricontrollo e invio dei messaggi approvati.

Prima di inviare, per ogni messaggio approvato in bozza:
1. calendario: giorni d'invio, festivi e periodi di pausa valgono anche qui (preavvisi e
   avvisi compresi); in un giorno non ammesso non parte nulla;
2. azione troppo vecchia (approvata da più di `send_max_delay_days`): superata;
3. residui ricalcolati con tutti gli estratti importati: se una rata citata è stata pagata
   o ridotta, il messaggio non parte (l'azione è superata, il motore la ripropone con i
   nuovi importi);
4. per i solleciti: blocco, promessa, abbinamento in attesa o movimento in coda arrivati
   dopo l'approvazione fermano l'invio (stesse regole del motore);
5. senza destinatario non si invia (resta da completare il contatto).
Le messe in mora via PEC non partono da qui: si esportano in PDF e si inviano a mano.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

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
from app.sending.transport import Sender, SendError, build_email

ACTOR = "outbox"


@dataclass
class DispatchResult:
    day: date
    sent: Counter = field(default_factory=Counter)  # per modello
    superseded: Counter = field(default_factory=Counter)  # per motivo
    skipped: Counter = field(default_factory=Counter)  # per motivo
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


class Outbox:
    def __init__(self, session: Session, cfg: TenantConfig, tenant: Tenant, sender: Sender):
        self.session, self.cfg, self.tenant, self.sender = session, cfg, tenant, sender

    def candidates(self) -> list[tuple[DunningAction, Message]]:
        return list(
            self.session.execute(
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
            ).tuples()
        )

    def dispatch(self, today: date) -> DispatchResult:
        result = DispatchResult(today)
        candidates = self.candidates()
        engine = DunningEngine(self.session, self.cfg, self.tenant, today)
        problem = send_day_problem(self.cfg, today)
        result.not_allowed = problem
        for action, msg in candidates:
            age = (today - action.planned_on).days
            if age > self.cfg.messaging.send_max_delay_days:
                self.supersede(action, today, f"non inviata entro {age} giorni", result)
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
            try:
                self.send(action, msg, today)
            except SendError as exc:
                result.error = str(exc)
                break  # server non raggiungibile: inutile insistere con gli altri
            result.sent[action.template] += 1
        self.session.flush()
        return result

    # --- controlli -----------------------------------------------------------------------

    def recheck(self, action: DunningAction, engine: DunningEngine, today: date) -> str | None:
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

    def supersede(self, action: DunningAction, today: date, reason: str, result) -> None:
        action.status = ActionStatus.SUPERSEDED
        action.decided_by, action.decided_on, action.decision_note = ACTOR, today, reason
        discard_message(self.session, action)
        if action.dunning_case_id:
            # Il livello raggiunto è quello dell'ultima azione ancora valida.
            case = self.session.get(DunningCase, action.dunning_case_id)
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

    # --- invio ---------------------------------------------------------------------------

    def attachments(self, action: DunningAction, msg: Message) -> list[Attachment]:
        if not msg.attachments:
            return []
        customer = self.session.get(Customer, action.customer_id)
        lang = load_language(self.cfg.slug, msg.generation["lingua"])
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

    def send(self, action: DunningAction, msg: Message, today: date) -> None:
        email = build_email(self.cfg, msg, self.attachments(action, msg))
        sent = self.sender.send(email)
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

    def _event(self, event_type, entity_type, entity_id, customer_id, reason, payload) -> None:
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


def mark_sent_manually(
    session: Session, tenant: Tenant, action: DunningAction, who: str, on: date
) -> Message:
    """Messa in mora inviata a mano via PEC: la si registra come eseguita."""
    if action.channel != MessageChannel.PEC:
        raise SendError(f"azione {action.id}: solo le PEC si registrano a mano")
    if action.status != ActionStatus.APPROVED or action.message_id is None:
        raise SendError(f"azione {action.id}: serve un'azione approvata con il messaggio")
    msg = session.get(Message, action.message_id)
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
