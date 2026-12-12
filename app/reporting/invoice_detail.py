"""Una fattura alla data di lavoro: dati, rate, cronologia e comunicazioni.

La cronologia mette insieme ciò che il sistema sa già: importazione, emissione e scadenze,
solleciti eseguiti, risposte del cliente, promesse, blocchi e contestazioni, incassi abbinati,
note, saldo. Le date sono quelle di lavoro (`planned_on`, data contabile), così la demo su una
data simulata non mostra il futuro; l'ora c'è solo quando il sistema la conosce davvero.
Le comunicazioni sono quelle delle pratiche che comprendono la fattura. Il testo delle email
dei clienti è dato non fidato: qui si legge e basta, lo mostra il modello sempre come testo.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.importers import archive
from app.models import (
    Allocation,
    BankTransaction,
    Customer,
    DunningAction,
    DunningActionItem,
    Event,
    Hold,
    Installment,
    Invoice,
    Message,
    Promise,
    SourceFile,
    User,
)
from app.models.enums import (
    CREDIT_NOTE_TYPES,
    ActionKind,
    ActionStatus,
    AllocationStatus,
    HoldReason,
    MessageDirection,
    PromiseStatus,
)
from app.receivables.aging import installment_lines
from app.reporting.invoices import HOLD_WORDS, InvoiceRow, invoice_rows, level_name

ZERO = Decimal("0.00")
NOTE_EVENT = "invoice_note"

CATEGORY_WORDS = {
    "gia_pagato": "dice di aver già pagato",
    "promessa": "promette il pagamento",
    "contestazione": "contesta",
    "richiesta_documenti": "chiede documenti",
    "contatto_errato": "contatto sbagliato",
    "dilazione": "chiede una dilazione",
    "risposta_automatica": "risposta automatica",
    "altro": "altro",
}
CHANNELS = {"email": "email", "pec": "PEC"}
KIND_WORDS = {
    ActionKind.REMINDER: "Preavviso di scadenza",
    ActionKind.NOTICE: "Avviso al cliente",
    ActionKind.TASK: "Attività",
}
PROMISE_WORDS = {
    PromiseStatus.OPEN: "aperta",
    PromiseStatus.KEPT: "mantenuta",
    PromiseStatus.BROKEN: "non mantenuta",
    PromiseStatus.CANCELLED: "annullata",
}


@dataclass
class InstallmentView:
    seq: int
    due_date: date | None
    amount: Decimal
    paid: Decimal
    residual: Decimal
    days_overdue: int
    payment_method: str | None


@dataclass
class TimelineItem:
    on: date
    kind: str  # importazione · emissione · scadenza · sollecito · risposta · promessa ·
    #            blocco · incasso · nota · saldo
    title: str
    text: str = ""
    who: str = ""
    at: datetime | None = None  # ora, solo se il sistema la conosce
    tone: str = ""  # ok · warn · crit · blue · ""
    amount: Decimal | None = None
    order: int = 0  # a parità di giorno


@dataclass
class MessageView:
    id: int
    inbound: bool
    on: date | None
    at: datetime | None
    channel: str
    subject: str
    body: str  # testo semplice; per le risposte dei clienti: dato non fidato
    party: str  # destinatari o mittente
    status: str
    category: str | None


@dataclass
class InvoiceDetail:
    row: InvoiceRow
    invoice: Invoice
    customer: Customer
    installments: list[InstallmentView]
    timeline: list[TimelineItem]
    messages: list[MessageView]
    source_name: str | None
    source_available: bool
    disputes: list[Hold]  # contestazioni attive sulla fattura (si possono togliere da qui)
    customer_holds: list[Hold]  # blocchi attivi su tutto il cliente (si tolgono dal cliente)
    notes: list[Event] = field(default_factory=list)


def get_invoice(session: Session, tenant_id: int, invoice_id: int) -> Invoice | None:
    return session.scalar(
        select(Invoice).where(
            Invoice.tenant_id == tenant_id,
            Invoice.id == invoice_id,
            Invoice.document_type.not_in(CREDIT_NOTE_TYPES),
        )
    )


def active_holds(session: Session, tenant_id: int, customer_id: int, day: date) -> list[Hold]:
    return list(
        session.scalars(
            select(Hold)
            .where(
                Hold.tenant_id == tenant_id,
                Hold.customer_id == customer_id,
                Hold.starts_on <= day,
                (Hold.expires_on.is_(None)) | (Hold.expires_on >= day),
                Hold.released_at.is_(None),
            )
            .order_by(Hold.id)
        )
    )


def _names(session: Session, tenant_id: int) -> dict[str, str]:
    """Email → nome delle persone dell'azienda, per scrivere chi ha fatto cosa."""
    rows = session.execute(select(User.email, User.full_name).where(User.tenant_id == tenant_id))
    return {email: name for email, name in rows}


def person(who: str | None, names: dict[str, str]) -> str:
    if not who:
        return ""
    if who in {"dunning", "composer", "outbox", "inbound", "import", "reconciler", "test"}:
        return "Sistema"
    if who == "simulazione":
        return "Operatore simulato"
    if who == "classificatore":
        return "Classificatore"
    return names.get(who, who)


def invoice_detail(session: Session, cfg: TenantConfig, tenant_id: int, invoice_id: int,
                   day: date) -> InvoiceDetail | None:  # fmt: skip
    """La fattura alla data di lavoro; None se non c'è, è una nota di credito o è emessa
    dopo `day`. Ogni parte della cronologia viene da una funzione qui sotto, nell'ordine in
    cui la si aggiunge (a parità di giorno e di `order` conta l'ordine d'inserimento)."""
    invoice = get_invoice(session, tenant_id, invoice_id)
    if invoice is None:
        return None
    customer = session.get_one(Customer, invoice.customer_id)  # chiave esterna
    row = _row(session, cfg, tenant_id, day, invoice, customer)
    if row is None:  # emessa dopo la data di lavoro
        return None
    names = _names(session, tenant_id)
    installments = _installments(session, cfg, tenant_id, day, invoice, customer)
    inst_ids = [i.id for i in invoice.installments]
    source = session.get(SourceFile, invoice.source_file_id) if invoice.source_file_id else None

    timeline = _start_items(invoice, installments, source, day)
    actions = _actions(session, tenant_id, inst_ids, day)
    out_msgs = _outbound(session, tenant_id, actions)
    cases = {a.dunning_case_id for a in actions if a.dunning_case_id}
    timeline += _action_items(actions, out_msgs, names)
    inbound = _inbound(session, tenant_id, cases, day)
    timeline += _reply_items(inbound, day)
    timeline += _promise_items(session, tenant_id, cases, names, day)
    timeline += _hold_items(session, tenant_id, customer, invoice, names, day)
    payments, last_paid = _payment_items(session, tenant_id, invoice, inst_ids,
                                         len(installments), names, day)  # fmt: skip
    timeline += payments
    notes = _notes(session, tenant_id, invoice.id)
    timeline += _note_items(notes, names)
    if row.residual <= 0 and last_paid is not None:
        timeline.append(TimelineItem(on=last_paid, kind="saldo", title="Fattura saldata",
                                     tone="ok", order=10))  # fmt: skip
    timeline.sort(key=lambda t: (t.on, t.order, _naive(t.at)), reverse=True)

    disputes, customer_holds = _current_holds(session, tenant_id, customer, invoice, day)
    source_name, source_available = _source_file(cfg, source)
    return InvoiceDetail(
        row=row, invoice=invoice, customer=customer, installments=installments,
        timeline=timeline, messages=_message_views(out_msgs, inbound),
        source_name=source_name, source_available=source_available,
        disputes=disputes, customer_holds=customer_holds, notes=notes,
    )  # fmt: skip


def _current_holds(session: Session, tenant_id: int, customer: Customer, invoice: Invoice,
                   day: date) -> tuple[list[Hold], list[Hold]]:  # fmt: skip
    """Contestazioni attive sulla fattura e blocchi attivi su tutto il cliente."""
    current = active_holds(session, tenant_id, customer.id, day)
    disputes = [h for h in current if h.invoice_id == invoice.id
                and h.reason == HoldReason.DISPUTE]  # fmt: skip
    return disputes, [h for h in current if h.invoice_id is None]


def _source_file(cfg: TenantConfig, source: SourceFile | None) -> tuple[str | None, bool]:
    """Nome del file importato e se la copia c'è ancora nell'archivio (per scaricarla)."""
    if source is None:
        return None, False
    return source.filename, bool(archive.find(cfg.slug, source.sha256))


# --- dati della fattura --------------------------------------------------------------------


def _row(session: Session, cfg: TenantConfig, tenant_id: int, day: date, invoice: Invoice,
         customer: Customer) -> InvoiceRow | None:  # fmt: skip
    """La riga dell'elenco delle fatture (stato, residuo, ultimo sollecito)."""
    return next(
        (r for r in invoice_rows(session, cfg, tenant_id, day, customer_id=customer.id)
         if r.invoice_id == invoice.id),
        None,
    )  # fmt: skip


def _installments(session: Session, cfg: TenantConfig, tenant_id: int, day: date,
                  invoice: Invoice, customer: Customer) -> list[InstallmentView]:  # fmt: skip
    lines = [
        x
        for x in installment_lines(session, cfg, tenant_id, day, customer_id=customer.id)
        if x.invoice_id == invoice.id
    ]
    return [
        InstallmentView(x.seq, x.effective_due_date or x.due_date, x.amount, x.allocated,
                        max(x.residual, ZERO), x.days_overdue or 0 if x.residual > 0 else 0,
                        x.payment_method)
        for x in sorted(lines, key=lambda x: x.seq)
    ]  # fmt: skip


def _start_items(invoice: Invoice, installments: list[InstallmentView],
                 source: SourceFile | None, day: date) -> list[TimelineItem]:  # fmt: skip
    """Importazione, emissione e scadenze già arrivate."""
    out: list[TimelineItem] = []
    if source is not None and source.imported_at.date() <= day:  # demo: niente futuro
        out.append(TimelineItem(
            on=source.imported_at.date(), at=source.imported_at, kind="importazione",
            title="Fattura importata", text=f"Dal file {source.filename}", who="Sistema",
            order=0))  # fmt: skip
    out.append(TimelineItem(
        on=invoice.issue_date, kind="emissione", title="Fattura emessa",
        text=f"{len(installments)} {'rata' if len(installments) == 1 else 'rate'}", order=1,
    ))  # fmt: skip
    for x in installments:
        if x.due_date and x.due_date <= day:
            label = f"Scadenza rata {x.seq}" if len(installments) > 1 else "Scadenza"
            late = x.residual > 0 and x.due_date < day
            out.append(TimelineItem(
                on=x.due_date, kind="scadenza", title=label,
                text="non pagata" if late else "", tone="warn" if late else "",
                order=2))  # fmt: skip
    return out


# --- solleciti e risposte ------------------------------------------------------------------


def _actions(session: Session, tenant_id: int, inst_ids: list[int],
             day: date) -> list[DunningAction]:  # fmt: skip
    """Solleciti e altre azioni fino a `day` che comprendono una rata della fattura."""
    return list(session.scalars(
        select(DunningAction)
        .join(DunningActionItem, (DunningActionItem.tenant_id == DunningAction.tenant_id)
              & (DunningActionItem.action_id == DunningAction.id))
        .where(DunningAction.tenant_id == tenant_id,
               DunningActionItem.installment_id.in_(inst_ids),
               DunningAction.planned_on <= day)
        .distinct()
    ).all())  # fmt: skip


def _outbound(session: Session, tenant_id: int,
              actions: list[DunningAction]) -> dict[int, Message]:  # fmt: skip
    """I messaggi delle azioni, per id."""
    msg_ids = [a.message_id for a in actions if a.message_id]
    if not msg_ids:
        return {}
    return {
        m.id: m
        for m in session.scalars(select(Message).where(Message.tenant_id == tenant_id,
                                                       Message.id.in_(msg_ids)))
    }  # fmt: skip


def _action_title(a: DunningAction) -> str:
    if a.kind == ActionKind.MESSAGE:
        return f"{level_name(a.level)} inviato"
    if a.kind == ActionKind.TASK:
        return f"{level_name(a.level)}: attività per una persona"
    return f"{KIND_WORDS.get(a.kind, level_name(a.level))} inviato"


def _action_items(actions: list[DunningAction], out_msgs: dict[int, Message],
                  names: dict[str, str]) -> list[TimelineItem]:  # fmt: skip
    """Le azioni eseguite; l'ora solo se il messaggio è partito il giorno previsto."""
    out = []
    for a in actions:
        if a.status != ActionStatus.DONE:
            continue
        msg = out_msgs.get(a.message_id) if a.message_id else None
        at = msg.sent_at if msg and msg.sent_at and msg.sent_at.date() == a.planned_on else None
        channel = CHANNELS.get(a.channel or "", a.channel or "")
        approved = "con approvazione" if a.requires_approval else "automatico"
        out.append(TimelineItem(
            on=a.planned_on, at=at, kind="sollecito", title=_action_title(a),
            text=" · ".join(x for x in (channel, approved) if x),
            who=person(a.decided_by if a.requires_approval else "dunning", names),
            tone="blue", order=3))  # fmt: skip
    return out


def _inbound(session: Session, tenant_id: int, cases: set[int], day: date) -> list[Message]:
    """Le risposte del cliente nelle stesse pratiche, fino a `day`."""
    if not cases:
        return []
    inbound = session.scalars(
        select(Message).where(
            Message.tenant_id == tenant_id,
            Message.direction == MessageDirection.INBOUND,
            Message.dunning_case_id.in_(cases),
        ).order_by(Message.received_at)
    ).all()  # fmt: skip
    return [m for m in inbound if m.received_at is None or m.received_at.date() <= day]


def _reply_items(inbound: list[Message], day: date) -> list[TimelineItem]:
    return [
        TimelineItem(
            on=m.received_at.date() if m.received_at else day, at=m.received_at,
            kind="risposta", title="Risposta del cliente",
            text=CATEGORY_WORDS.get(m.classification or "", "da leggere"),
            who=m.from_address or "", order=4)
        for m in inbound
    ]  # fmt: skip


# --- promesse e blocchi --------------------------------------------------------------------


def _promise_items(session: Session, tenant_id: int, cases: set[int], names: dict[str, str],
                   day: date) -> list[TimelineItem]:  # fmt: skip
    promises = session.scalars(
        select(Promise).where(Promise.tenant_id == tenant_id,
                              Promise.dunning_case_id.in_(cases))
    ).all() if cases else []  # fmt: skip
    out = []
    for p in promises:
        made = p.created_at.date() if p.created_at else day
        if made > day:
            continue
        out.append(TimelineItem(
            on=made, kind="promessa", amount=p.amount,
            title=f"Promessa di pagamento al {p.promised_date:%d/%m/%Y}",
            text=PROMISE_WORDS.get(p.status, p.status),
            who=person(p.created_by, names),
            tone="ok" if p.status == PromiseStatus.KEPT else
                 "crit" if p.status == PromiseStatus.BROKEN else "", order=5))  # fmt: skip
    return out


def _hold_items(session: Session, tenant_id: int, customer: Customer, invoice: Invoice,
                names: dict[str, str], day: date) -> list[TimelineItem]:  # fmt: skip
    """Blocchi del cliente e della fattura iniziati fino a `day`, e quando sono stati tolti."""
    holds = session.scalars(
        select(Hold).where(
            Hold.tenant_id == tenant_id,
            Hold.customer_id == customer.id,
            (Hold.invoice_id == invoice.id) | Hold.invoice_id.is_(None),
            Hold.starts_on <= day,
        )
    ).all()
    out = []
    for h in holds:
        word = HOLD_WORDS.get(h.reason, h.reason)
        scope = "sulla fattura" if h.invoice_id else "su tutto il cliente"
        dispute = h.reason == HoldReason.DISPUTE
        title = ("Fattura contestata" if dispute and h.invoice_id
                 else f"Solleciti fermi {scope}: {word}")  # fmt: skip
        out.append(TimelineItem(
            on=h.starts_on, kind="blocco", title=title, text=h.note or "",
            who=person(h.created_by, names), tone="crit" if dispute else "warn",
            order=6))  # fmt: skip
        if h.released_at is not None:
            out.append(TimelineItem(
                on=min(h.released_at.date(), day), at=h.released_at, kind="blocco",
                title="Contestazione tolta" if dispute else "Solleciti ripresi",
                who=person(h.released_by, names), order=7))  # fmt: skip
    return out


# --- incassi e note ------------------------------------------------------------------------


def _payment_items(session: Session, tenant_id: int, invoice: Invoice, inst_ids: list[int],
                   count: int, names: dict[str, str],
                   day: date) -> tuple[list[TimelineItem], date | None]:  # fmt: skip
    """Incassi confermati fino a `day` e il giorno dell'ultimo (`count`: numero di rate)."""
    allocations = session.execute(
        select(Allocation, BankTransaction, Installment.seq)
        .join(Installment, (Installment.tenant_id == Allocation.tenant_id)
              & (Installment.id == Allocation.installment_id))
        .outerjoin(BankTransaction, (BankTransaction.tenant_id == Allocation.tenant_id)
                   & (BankTransaction.id == Allocation.bank_transaction_id))
        .where(Allocation.tenant_id == tenant_id, Allocation.installment_id.in_(inst_ids),
               Allocation.status == AllocationStatus.CONFIRMED)
    ).all()  # fmt: skip
    out = []
    last_paid: date | None = None
    for alloc, tx, seq in allocations:
        if tx is not None:
            on = tx.booking_date
            text = tx.payer_name or tx.description or "bonifico"
        else:
            on = alloc.confirmed_at.date() if alloc.confirmed_at else invoice.issue_date
            text = "nota di credito"
        if on > day:
            continue
        last_paid = max(last_paid or on, on)
        rate = f" (rata {seq})" if count > 1 else ""
        out.append(TimelineItem(
            on=on, kind="incasso", title=f"Incasso abbinato{rate}", text=text,
            amount=alloc.amount, who=person(alloc.confirmed_by, names), tone="ok",
            order=8))  # fmt: skip
    return out, last_paid


def _notes(session: Session, tenant_id: int, invoice_id: int) -> list[Event]:
    return list(
        session.scalars(
            select(Event)
            .where(Event.tenant_id == tenant_id, Event.event_type == NOTE_EVENT,
                   Event.entity_type == "invoice", Event.entity_id == invoice_id)
            .order_by(Event.id.desc())
        )
    )  # fmt: skip


def _note_items(notes: list[Event], names: dict[str, str]) -> list[TimelineItem]:
    return [
        TimelineItem(on=n.occurred_at.date(), at=n.occurred_at, kind="nota", title="Nota",
                     text=n.reason or "", who=person(n.actor, names), order=9)
        for n in notes
    ]  # fmt: skip


def _message_views(out_msgs: dict[int, Message], inbound: list[Message]) -> list[MessageView]:
    """Messaggi partiti e risposte, dal più recente."""
    messages = [
        _message_view(m, False)
        for m in out_msgs.values()
        if m.sent_at is not None or m.status in ("sent", "delivered", "bounced")
    ]
    messages += [_message_view(m, True) for m in inbound]  # fmt: skip
    messages.sort(key=lambda m: (m.on or date.min, _naive(m.at)), reverse=True)
    return messages


def _naive(at: datetime | None) -> datetime:
    return at.replace(tzinfo=None) if at else datetime.min


def _message_view(m: Message, inbound: bool) -> MessageView:
    at = m.received_at if inbound else m.sent_at
    party = m.from_address or "" if inbound else ", ".join(m.to_addresses or [])
    return MessageView(
        id=m.id, inbound=inbound, on=at.date() if at else None, at=at,
        channel=CHANNELS.get(m.channel, m.channel), subject=m.subject or "(senza oggetto)",
        body=(m.body_text or "").strip(), party=party, status=m.status,
        category=CATEGORY_WORDS.get(m.classification or "") if inbound else None,
    )  # fmt: skip
