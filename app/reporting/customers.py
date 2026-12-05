"""Clienti alla data di lavoro: elenco con lo stato e scheda con la situazione economica.

Il residuo viene sempre dalle allocazioni confermate (`installment_lines`), le date sono quelle
di lavoro: un incasso conta dalla sua data contabile, un'azione dal giorno in cui è proposta.
Lo stato del cliente segue un ordine fisso, dal più forte: escluso in configurazione, solleciti
bloccati, promessa di pagamento aperta, pratica di sollecito aperta, scaduto, in regola.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import (
    Allocation,
    BankTransaction,
    Contact,
    Customer,
    DunningAction,
    DunningCase,
    Event,
    Hold,
    Installment,
    Invoice,
    Message,
    Promise,
)
from app.models.enums import (
    AllocationMethod,
    AllocationStatus,
    CaseStatus,
    ContactRole,
    PromiseStatus,
)
from app.receivables.aging import NOT_DUE, UNDATED, bucket_labels, installment_lines
from app.reporting.invoices import HOLD_WORDS, level_name

ZERO = Decimal("0.00")

EXCLUDED, HELD, PROMISE, DUNNING, OVERDUE, OK = (
    "Escluso", "Bloccato", "Promessa", "In sollecito", "Scaduto", "In regola",
)  # fmt: skip
STATUSES = [OVERDUE, DUNNING, PROMISE, HELD, EXCLUDED, OK]  # ordine delle schede
TONES = {EXCLUDED: "", HELD: "violet", PROMISE: "blue", DUNNING: "warn", OVERDUE: "crit",
         OK: "ok"}  # fmt: skip
ALLOCATION_WORDS = {
    AllocationStatus.CONFIRMED: "confermato",
    AllocationStatus.PROPOSED: "da confermare",
    AllocationStatus.CANCELLED: "annullato",
}
METHOD_WORDS = {
    AllocationMethod.EXACT: "automatico, fattura e importo",
    AllocationMethod.CUSTOMER_AMOUNT: "automatico, importo",
    AllocationMethod.FUZZY: "automatico, nome simile",
    AllocationMethod.LLM: "proposto con l'AI",
    AllocationMethod.MANUAL: "a mano",
    AllocationMethod.CREDIT_NOTE: "nota di credito",
}


@dataclass
class CustomerRow:
    id: int
    name: str
    erp_code: str | None
    vat: str
    email: str | None
    phone: str | None
    open_invoices: int
    outstanding: Decimal  # residuo aperto (scaduto e a scadere)
    overdue: Decimal
    max_days: int
    last_payment: date | None
    status: str
    status_note: str  # «Sollecito 2», «contestazione», «al 15/09»…

    @property
    def tone(self) -> str:
        return TONES[self.status]


def _vat(c: Customer) -> str:
    return f"{c.vat_country or ''}{c.vat_number}" if c.vat_number else (c.tax_code or "")


def _contacts(session: Session, tenant_id: int) -> dict[int, Contact]:
    """Il referente da mostrare: principale dell'amministrazione, poi il primo attivo."""
    out: dict[int, Contact] = {}
    rank = {ContactRole.ADMINISTRATION: 0, ContactRole.SALES: 1, ContactRole.OTHER: 2}
    rows = session.scalars(select(Contact).where(Contact.tenant_id == tenant_id, Contact.active))
    for c in sorted(rows, key=lambda c: (not c.is_primary, rank.get(c.role, 3), c.id)):
        out.setdefault(c.customer_id, c)
    return out


def _last_payments(session: Session, tenant_id: int, day: date) -> dict[int, date]:
    rows = session.execute(
        select(Invoice.customer_id, func.max(BankTransaction.booking_date))
        .select_from(Allocation)
        .join(Installment, (Installment.tenant_id == Allocation.tenant_id)
              & (Installment.id == Allocation.installment_id))
        .join(Invoice, (Invoice.tenant_id == Installment.tenant_id)
              & (Invoice.id == Installment.invoice_id))
        .join(BankTransaction, (BankTransaction.tenant_id == Allocation.tenant_id)
              & (BankTransaction.id == Allocation.bank_transaction_id))
        .where(Allocation.tenant_id == tenant_id,
               Allocation.status == AllocationStatus.CONFIRMED,
               BankTransaction.booking_date <= day)
        .group_by(Invoice.customer_id)
    )  # fmt: skip
    return {cid: d for cid, d in rows}


def active_holds(session: Session, tenant_id: int, day: date,
                 customer_id: int | None = None) -> list[Hold]:  # fmt: skip
    q = select(Hold).where(
        Hold.tenant_id == tenant_id, Hold.starts_on <= day, Hold.released_at.is_(None),
        (Hold.expires_on.is_(None)) | (Hold.expires_on >= day),
    )  # fmt: skip
    if customer_id is not None:
        q = q.where(Hold.customer_id == customer_id)
    return list(session.scalars(q.order_by(Hold.id)))


def customer_rows(session: Session, cfg: TenantConfig, tenant_id: int, day: date,
                  only: int | None = None) -> list[CustomerRow]:  # fmt: skip
    q = select(Customer).where(Customer.tenant_id == tenant_id)
    if only is not None:
        q = q.where(Customer.id == only)
    customers = list(session.scalars(q))
    lines = installment_lines(session, cfg, tenant_id, day, customer_id=only, open_only=True)
    open_invoices: dict[int, set[int]] = defaultdict(set)
    outstanding: dict[int, Decimal] = defaultdict(lambda: ZERO)
    overdue: dict[int, Decimal] = defaultdict(lambda: ZERO)
    max_days: dict[int, int] = defaultdict(int)
    for x in lines:
        if x.residual <= 0:
            continue
        open_invoices[x.customer_id].add(x.invoice_id)
        outstanding[x.customer_id] += x.residual
        if x.days_overdue and x.days_overdue > 0:
            overdue[x.customer_id] += x.residual
            max_days[x.customer_id] = max(max_days[x.customer_id], x.days_overdue)
    contacts = _contacts(session, tenant_id)
    last = _last_payments(session, tenant_id, day)
    holds = {h.customer_id: h for h in active_holds(session, tenant_id, day)
             if h.invoice_id is None}  # fmt: skip
    promises: dict[int, date] = {}
    open_promises = select(Promise).where(Promise.tenant_id == tenant_id,
                                          Promise.status == PromiseStatus.OPEN)  # fmt: skip
    for p in session.scalars(open_promises):
        promises[p.customer_id] = min(p.promised_date, promises.get(p.customer_id, p.promised_date))
    cases = {c.customer_id: c for c in session.scalars(select(DunningCase).where(
        DunningCase.tenant_id == tenant_id, DunningCase.status == CaseStatus.OPEN,
        DunningCase.opened_on <= day))}  # fmt: skip
    excluded = cfg.dunning.excluded_customers

    rows = []
    for c in customers:
        cid = c.id
        contact = contacts.get(cid)
        if c.erp_code and c.erp_code in excluded:
            status, note = EXCLUDED, excluded[c.erp_code] or "dalla configurazione"
        elif cid in holds:
            status, note = HELD, HOLD_WORDS.get(holds[cid].reason, holds[cid].reason)
        elif cid in promises and overdue[cid] > 0:
            status, note = PROMISE, f"al {promises[cid]:%d/%m/%Y}"
        elif cid in cases and overdue[cid] > 0:
            level = cases[cid].current_level
            status, note = DUNNING, level_name(level) if level else "pratica aperta"
        elif overdue[cid] > 0:
            status, note = OVERDUE, f"{max_days[cid]} gg"
        else:
            status, note = OK, ""
        rows.append(CustomerRow(
            cid, c.legal_name, c.erp_code, _vat(c), contact.email if contact else None,
            contact.phone if contact else None, len(open_invoices[cid]), outstanding[cid],
            overdue[cid], max_days[cid], last.get(cid), status, note,
        ))  # fmt: skip
    return rows


# --- scheda del cliente -------------------------------------------------------------------------


@dataclass
class Payment:
    on: date | None
    invoice_id: int
    number: str
    seq: int
    amount: Decimal
    status: str
    method: str
    source: str  # chi ha pagato e causale (dalla banca), o la nota di credito


@dataclass
class Behaviour:
    """Come ha pagato negli ultimi 12 mesi: rate saldate e ritardo rispetto alla scadenza."""

    paid: int = 0
    on_time: int = 0
    average_delay: float | None = None  # giorni dopo la scadenza (negativo: in anticipo)

    @property
    def on_time_pct(self) -> int | None:
        return round(self.on_time / self.paid * 100) if self.paid else None


@dataclass
class CustomerDetail:
    customer: Customer
    row: CustomerRow
    contacts: list[Contact]
    lines: list  # rate aperte
    buckets: list[tuple[str, Decimal]]  # fascia di ritardo → residuo (scaduto)
    not_due: Decimal
    behaviour: Behaviour
    payments: list[Payment]
    promises: list[Promise]
    holds: list[tuple[Hold, str | None, bool]]  # blocco, numero fattura, attivo
    notes: list[Event]
    messages: list[Message]
    case: DunningCase | None
    excluded: str | None
    actions: list[DunningAction] = field(default_factory=list)


def bucket_title(label: str) -> str:
    if label.startswith("oltre_"):
        return f"oltre {label.removeprefix('oltre_')} giorni"
    return f"{label} giorni"


def customer_detail(session: Session, cfg: TenantConfig, tenant_id: int, customer_id: int,
                    day: date) -> CustomerDetail | None:  # fmt: skip
    customer = session.get(Customer, customer_id)
    if customer is None or customer.tenant_id != tenant_id:
        return None
    (row,) = customer_rows(session, cfg, tenant_id, day, only=customer_id)
    contacts = list(session.scalars(select(Contact).where(
        Contact.tenant_id == tenant_id, Contact.customer_id == customer_id)
        .order_by(Contact.active.desc(), Contact.is_primary.desc(), Contact.role,
                  Contact.id)))  # fmt: skip
    lines = [x for x in installment_lines(session, cfg, tenant_id, day, customer_id=customer_id,
                                          open_only=True) if x.residual > 0]  # fmt: skip
    labels = [x for x in bucket_labels(cfg.scheduling.aging_buckets) if x != NOT_DUE]
    sums = dict.fromkeys(labels, ZERO)
    not_due = ZERO
    for x in lines:
        if x.bucket == NOT_DUE:
            not_due += x.residual
        elif x.bucket != UNDATED:
            sums[x.bucket] += x.residual
    payments = _payments(session, tenant_id, customer_id, day)
    behaviour = _behaviour(session, cfg, tenant_id, customer_id, day)
    promises = list(session.scalars(select(Promise).where(
        Promise.tenant_id == tenant_id, Promise.customer_id == customer_id)
        .order_by(Promise.id.desc())))  # fmt: skip
    numbers = {i: n for i, n in session.execute(select(Invoice.id, Invoice.number).where(
        Invoice.tenant_id == tenant_id, Invoice.customer_id == customer_id))}  # fmt: skip
    active = {h.id for h in active_holds(session, tenant_id, day, customer_id)}
    holds = [(h, numbers.get(h.invoice_id) if h.invoice_id else None, h.id in active)
             for h in session.scalars(select(Hold).where(
                 Hold.tenant_id == tenant_id, Hold.customer_id == customer_id,
                 Hold.starts_on <= day).order_by(Hold.id.desc()))]  # fmt: skip
    notes = list(session.scalars(select(Event).where(
        Event.tenant_id == tenant_id, Event.customer_id == customer_id,
        Event.event_type == "customer_note").order_by(Event.id.desc())))  # fmt: skip
    messages = [m for m in session.scalars(select(Message).where(
        Message.tenant_id == tenant_id, Message.customer_id == customer_id)
        .order_by(Message.id.desc())) if (_message_day(m) or day) <= day]  # fmt: skip
    case = session.scalar(select(DunningCase).where(
        DunningCase.tenant_id == tenant_id, DunningCase.customer_id == customer_id,
        DunningCase.status == CaseStatus.OPEN))  # fmt: skip
    actions = list(session.scalars(select(DunningAction).where(
        DunningAction.tenant_id == tenant_id, DunningAction.customer_id == customer_id,
        DunningAction.planned_on <= day)
        .order_by(DunningAction.planned_on.desc(), DunningAction.id.desc())))  # fmt: skip
    excluded = None
    if customer.erp_code and customer.erp_code in cfg.dunning.excluded_customers:
        excluded = cfg.dunning.excluded_customers[customer.erp_code] or "dalla configurazione"
    return CustomerDetail(customer, row, contacts, lines, [(k, sums[k]) for k in labels], not_due,
                          behaviour, payments, promises, holds, notes, messages, case, excluded,
                          actions)  # fmt: skip


def _message_day(m: Message) -> date | None:
    when = m.received_at or m.sent_at
    return when.date() if when else None


def _payments(session: Session, tenant_id: int, customer_id: int, day: date) -> list[Payment]:
    credit = Invoice.__table__.alias("credit")
    rows = session.execute(
        select(Allocation, Invoice.id, Invoice.number, Installment.seq,
               BankTransaction.booking_date, BankTransaction.payer_name,
               BankTransaction.description, credit.c.number, credit.c.issue_date)
        .join(Installment, (Installment.tenant_id == Allocation.tenant_id)
              & (Installment.id == Allocation.installment_id))
        .join(Invoice, (Invoice.tenant_id == Installment.tenant_id)
              & (Invoice.id == Installment.invoice_id))
        .outerjoin(BankTransaction, (BankTransaction.tenant_id == Allocation.tenant_id)
                   & (BankTransaction.id == Allocation.bank_transaction_id))
        .outerjoin(credit, (credit.c.tenant_id == Allocation.tenant_id)
                   & (credit.c.id == Allocation.credit_note_id))
        .where(Allocation.tenant_id == tenant_id, Invoice.customer_id == customer_id)
    )  # fmt: skip
    out = []
    for a, inv_id, number, seq, booked, payer, text, cn_number, cn_date in rows:
        on = booked or cn_date
        if on is not None and on > day:
            continue
        source = (f"nota di credito {cn_number}" if cn_number
                  else " · ".join(x for x in (payer, text) if x))  # fmt: skip
        out.append(Payment(on, inv_id, number, seq, a.amount,
                           ALLOCATION_WORDS.get(a.status, a.status),
                           METHOD_WORDS.get(a.method, a.method), source))  # fmt: skip
    out.sort(key=lambda p: (p.on or date.min, p.number), reverse=True)
    return out


def _behaviour(session: Session, cfg: TenantConfig, tenant_id: int, customer_id: int,
               day: date) -> Behaviour:  # fmt: skip
    """Rate saldate negli ultimi 12 mesi (con un incasso della banca): ritardo medio dalla
    scadenza all'ultimo incasso che le ha chiuse."""
    since = day - timedelta(days=365)
    paid_lines = {x.installment_id: x for x in installment_lines(
        session, cfg, tenant_id, day, customer_id=customer_id)
        if x.residual <= 0 and x.due_date is not None}  # fmt: skip
    if not paid_lines:
        return Behaviour()
    last = session.execute(
        select(Allocation.installment_id, func.max(BankTransaction.booking_date))
        .join(BankTransaction, (BankTransaction.tenant_id == Allocation.tenant_id)
              & (BankTransaction.id == Allocation.bank_transaction_id))
        .where(Allocation.tenant_id == tenant_id,
               Allocation.status == AllocationStatus.CONFIRMED,
               Allocation.installment_id.in_(list(paid_lines)),
               BankTransaction.booking_date <= day)
        .group_by(Allocation.installment_id)
    )  # fmt: skip
    delays = [(on - paid_lines[iid].due_date).days for iid, on in last if on >= since]
    if not delays:
        return Behaviour()
    return Behaviour(len(delays), sum(1 for d in delays if d <= 0), sum(delays) / len(delays))
