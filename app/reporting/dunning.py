"""I solleciti alla data di lavoro, per la pagina Solleciti.

Quattro gruppi: da approvare (proposte del motore e solleciti personalizzati), pronti da
inviare (approvati, email o PEC non ancora partite), attività (telefonate e recupero legale
approvati, da fare) e inviati (storico, con l'esito). L'esito di un sollecito inviato viene da
ciò che è successo dopo: pagamento delle fatture citate, risposta del cliente nella pratica,
mancata consegna. Le date sono quelle di lavoro (`planned_on`, data contabile).
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import (
    Contact,
    Customer,
    DunningAction,
    DunningActionItem,
    DunningCase,
    Event,
    Installment,
    Invoice,
    Message,
)
from app.models.enums import (
    ActionKind,
    ActionStatus,
    MessageChannel,
    MessageDirection,
    MessageStatus,
)
from app.receivables.aging import installment_lines
from app.reporting.invoice_detail import CATEGORY_WORDS, CHANNELS
from app.reporting.invoices import level_name

ZERO = Decimal("0.00")
MANUAL_EVENT = "dunning_action_manual"  # sollecito personalizzato, creato da una persona

KIND_LABELS = {
    ActionKind.MESSAGE: "Sollecito",
    ActionKind.REMINDER: "Preavviso",
    ActionKind.NOTICE: "Avviso",
    ActionKind.TASK: "Attività",
}
GROUPS = {
    "approvare": "Da approvare",
    "pronti": "Pronti da inviare",
    "attivita": "Attività",
    "inviati": "Inviati",
}


@dataclass
class ActionRow:
    action: DunningAction
    customer_id: int
    customer_name: str
    invoices: list[tuple[int, str]]  # (id, numero), nell'ordine delle scadenze
    total: Decimal  # importo sollecitato
    residual: Decimal  # quanto resta oggi di quelle rate
    days_overdue: int  # ritardo massimo oggi
    level: str  # «Sollecito 1», «Messa in mora»
    rank: int  # 0 nessuna barra (preavviso, avvisi) · 1 · 2 · 3 · 4 (messa in mora e oltre)
    manual: bool  # sollecito personalizzato
    kind: str
    channel: str
    recipients: list[str]
    message: Message | None
    sent_on: date | None
    outcome: str
    outcome_tone: str  # ok · warn · crit · blue · ""
    next_action: str
    issues: list[str] = field(default_factory=list)

    @property
    def id(self) -> int:
        return self.action.id

    @property
    def is_pec(self) -> bool:
        return self.action.channel == MessageChannel.PEC


def level_rank(cfg: TenantConfig, action: DunningAction) -> int:
    if action.kind in (ActionKind.REMINDER, ActionKind.NOTICE):
        return 0
    order = [lv.level for lv in cfg.dunning.escalation]
    if action.level not in order:
        return 1
    return min(order.index(action.level) + 1, 4)


def label_for(cfg: TenantConfig, action: DunningAction) -> str:
    if action.kind == ActionKind.REMINDER:
        return "Preavviso di scadenza"
    if action.kind == ActionKind.NOTICE:
        return level_name(action.template or action.level)
    return level_name(action.level)


def manual_ids(session: Session, tenant_id: int) -> set[int]:
    return set(
        session.scalars(
            select(Event.entity_id).where(
                Event.tenant_id == tenant_id, Event.event_type == MANUAL_EVENT
            )
        )
    )


def _query(group: str):
    q = select(DunningAction)
    if group == "approvare":
        return q.where(DunningAction.status == ActionStatus.PENDING_APPROVAL)
    if group == "pronti":
        return q.where(DunningAction.status == ActionStatus.APPROVED,
                       DunningAction.kind != ActionKind.TASK)  # fmt: skip
    if group == "attivita":
        return q.where(DunningAction.status == ActionStatus.APPROVED,
                       DunningAction.kind == ActionKind.TASK)  # fmt: skip
    if group == "inviati":
        return q.where(DunningAction.status == ActionStatus.DONE,
                       DunningAction.kind != ActionKind.TASK)  # fmt: skip
    raise ValueError(group)


def action_rows(session: Session, cfg: TenantConfig, tenant_id: int, day: date, group: str,
                ids: set[int] | None = None) -> list[ActionRow]:  # fmt: skip
    q = _query(group).where(DunningAction.tenant_id == tenant_id, DunningAction.planned_on <= day)
    if ids is not None:
        q = q.where(DunningAction.id.in_(ids))
    actions = list(session.scalars(q.order_by(DunningAction.planned_on.desc(),
                                              DunningAction.id.desc())))  # fmt: skip
    if not actions:
        return []
    return rows_for(session, cfg, tenant_id, day, actions)


def rows_for(session: Session, cfg: TenantConfig, tenant_id: int, day: date,
             actions: list[DunningAction]) -> list[ActionRow]:  # fmt: skip
    action_ids = [a.id for a in actions]
    customers = {
        c.id: c
        for c in session.scalars(select(Customer).where(
            Customer.tenant_id == tenant_id,
            Customer.id.in_({a.customer_id for a in actions})))
    }  # fmt: skip
    items: dict[int, list] = defaultdict(list)
    for item, inv_id, number in session.execute(
        select(DunningActionItem, Invoice.id, Invoice.number)
        .join(Installment, (Installment.tenant_id == DunningActionItem.tenant_id)
              & (Installment.id == DunningActionItem.installment_id))
        .join(Invoice, (Invoice.tenant_id == Installment.tenant_id)
              & (Invoice.id == Installment.invoice_id))
        .where(DunningActionItem.tenant_id == tenant_id,
               DunningActionItem.action_id.in_(action_ids))
        .order_by(DunningActionItem.due_date, Invoice.number)
    ):  # fmt: skip
        items[item.action_id].append((item, inv_id, number))
    residual_now = {
        x.installment_id: max(x.residual, ZERO)
        for cid in {a.customer_id for a in actions}
        for x in installment_lines(session, cfg, tenant_id, day, customer_id=cid)
    }
    messages = {
        m.id: m
        for m in session.scalars(select(Message).where(
            Message.tenant_id == tenant_id,
            Message.id.in_([a.message_id for a in actions if a.message_id])))
    }  # fmt: skip
    case_ids = {a.dunning_case_id for a in actions if a.dunning_case_id}
    cases = {
        c.id: c
        for c in session.scalars(select(DunningCase).where(
            DunningCase.tenant_id == tenant_id, DunningCase.id.in_(case_ids)))
    } if case_ids else {}  # fmt: skip
    replies: dict[int, list[Message]] = defaultdict(list)
    if case_ids:
        for m in session.scalars(select(Message).where(
                Message.tenant_id == tenant_id, Message.direction == MessageDirection.INBOUND,
                Message.dunning_case_id.in_(case_ids)).order_by(Message.received_at)):  # fmt: skip
            replies[m.dunning_case_id].append(m)
    manual = manual_ids(session, tenant_id)
    contacts = _primary_emails(session, tenant_id, {a.customer_id for a in actions})

    rows = []
    for a in actions:
        its = items.get(a.id, [])
        invoices = list(dict.fromkeys((inv_id, number) for _, inv_id, number in its))
        residual = sum((residual_now.get(it.installment_id, ZERO) for it, _, _ in its), ZERO)
        late = max(((day - it.due_date).days for it, _, _ in its), default=0)
        msg = messages.get(a.message_id) if a.message_id else None
        sent_on = a.planned_on if a.status == ActionStatus.DONE else None
        if msg is not None:
            recipients = list(msg.to_addresses or [])
        else:
            recipients = contacts.get(a.customer_id, [])
        outcome, tone = _outcome(a, msg, its, residual, replies.get(a.dunning_case_id, []),
                                 sent_on, day)  # fmt: skip
        case = cases.get(a.dunning_case_id) if a.dunning_case_id else None
        rows.append(ActionRow(
            action=a, customer_id=a.customer_id,
            customer_name=customers[a.customer_id].legal_name if a.customer_id in customers
            else "?",
            invoices=invoices, total=a.total, residual=residual, days_overdue=max(late, 0),
            level=label_for(cfg, a), rank=level_rank(cfg, a), manual=a.id in manual,
            kind=KIND_LABELS.get(a.kind, a.kind),
            channel=CHANNELS.get(a.channel or "", "telefono" if a.kind == ActionKind.TASK
                                 else a.channel or ""),
            recipients=recipients, message=msg, sent_on=sent_on, outcome=outcome,
            outcome_tone=tone, next_action=_next(case, day), issues=list(a.issues or []),
        ))  # fmt: skip
    return rows


def _primary_emails(session: Session, tenant_id: int, customer_ids: set[int]) -> dict:
    out: dict[int, list[str]] = defaultdict(list)
    for c in session.scalars(select(Contact).where(
            Contact.tenant_id == tenant_id, Contact.customer_id.in_(customer_ids),
            Contact.is_primary.is_(True)).order_by(Contact.id)):  # fmt: skip
        if c.email and c.email not in out[c.customer_id]:
            out[c.customer_id].append(c.email)
    return out


def _outcome(action, msg, items, residual, replies, sent_on, day) -> tuple[str, str]:
    if action.status == ActionStatus.PENDING_APPROVAL:
        return "Da approvare", "warn"
    if action.status == ActionStatus.APPROVED:
        if action.kind == ActionKind.TASK:
            return "Da fare", "warn"
        return ("Da inviare a mano (PEC)" if action.channel == MessageChannel.PEC
                else "Pronto da inviare"), "blue"  # fmt: skip
    if items and residual <= 0:
        return "Pagato dopo il sollecito", "ok"
    after = [m for m in replies if sent_on is None or (m.received_at
             and sent_on <= m.received_at.date() <= day)]  # fmt: skip
    if after:
        last = after[-1]
        word = CATEGORY_WORDS.get(last.classification or "", "da leggere")
        return f"Risposta: {word}", "blue"
    if items and residual < sum((it.residual for it, _, _ in items), ZERO):
        return "Pagato in parte", "ok"
    if msg is not None:
        if msg.status == MessageStatus.BOUNCED:
            return "Non consegnato", "crit"
        if msg.status == MessageStatus.FAILED:
            return "Invio fallito", "crit"
        if msg.status == MessageStatus.DELIVERED:
            return "Consegnato", ""
        if msg.status == MessageStatus.SENDING:
            return "Invio da verificare", "warn"
    return "Inviato", ""


def _next(case: DunningCase | None, day: date) -> str:
    if case is None or not case.next_action or not case.next_action_on:
        return "–"
    name = level_name(case.next_action)
    if case.next_action_on <= day:
        return f"{name}: da oggi" if case.next_action_on == day else f"{name}: già dovuto"
    return f"{name} dal {case.next_action_on:%d/%m}"


def group_counts(session: Session, tenant_id: int, day: date) -> dict[str, int]:
    out = {}
    for g in GROUPS:
        q = _query(g).where(DunningAction.tenant_id == tenant_id,
                            DunningAction.planned_on <= day)  # fmt: skip
        out[g] = len(session.scalars(q.with_only_columns(DunningAction.id)).all())
    return out
