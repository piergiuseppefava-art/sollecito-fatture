"""Scadenzario a una data: residui, giorni di ritardo, fasce di anzianità, saldi per cliente.

A una data `as_of` contano solo:
- le fatture emesse entro quella data;
- le allocazioni confermate la cui origine è anteriore o uguale (data contabile del
  movimento o data della nota di credito). Così si può ricostruire lo stato di un giorno
  passato (simulazione della Fase 6);
- le allocazioni annullate, ma solo prima dell'annullamento: una RiBa insoluta ha pagato la
  rata dall'accredito fino alla data contabile dell'insoluto; un annullamento manuale conta
  dal giorno in cui è stato fatto;
- le proposte (abbinamenti in attesa) la cui origine è anteriore o uguale.
Gli incassi si possono tagliare a una data diversa (`payments_as_of`): il motore dei
solleciti vede l'estratto conto con un giorno di ritardo.

I giorni di ritardo si contano dalla scadenza utile (primo giorno lavorativo).
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, aliased

from app.config import TenantConfig
from app.models import (
    Allocation,
    BankTransaction,
    Customer,
    Installment,
    Invoice,
    ReconciliationResult,
)
from app.models.enums import CREDIT_NOTE_TYPES, AllocationStatus, ReconciliationOutcome
from app.receivables.calendar import get_calendar

ZERO = Decimal("0.00")
NOT_DUE = "non_scaduto"
UNDATED = "senza_scadenza"


def bucket_labels(thresholds: tuple[int, ...]) -> list[str]:
    labels, low = [NOT_DUE], 1
    for t in thresholds:
        labels.append(f"{low}-{t}")
        low = t + 1
    labels.append(f"oltre_{thresholds[-1]}")
    return labels


def bucket_for(days_overdue: int | None, thresholds: tuple[int, ...]) -> str:
    if days_overdue is None:
        return UNDATED
    if days_overdue <= 0:
        return NOT_DUE
    low = 1
    for t in thresholds:
        if days_overdue <= t:
            return f"{low}-{t}"
        low = t + 1
    return f"oltre_{thresholds[-1]}"


@dataclass(frozen=True)
class InstallmentLine:
    installment_id: int
    invoice_id: int
    customer_id: int
    document_type: str
    number: str
    issue_date: date
    seq: int
    due_date: date | None
    effective_due_date: date | None
    due_date_source: str | None
    payment_method: str | None
    amount: Decimal
    allocated: Decimal
    residual: Decimal
    pending: Decimal  # abbinamenti proposti, in attesa di conferma
    days_overdue: int | None
    bucket: str


@dataclass
class CustomerBalance:
    customer_id: int
    erp_code: str | None
    legal_name: str
    overdue: Decimal = ZERO
    not_due: Decimal = ZERO
    undated: Decimal = ZERO  # rate senza scadenza: non sollecitabili
    buckets: dict[str, Decimal] = field(default_factory=dict)
    oldest_overdue_due: date | None = None
    max_days_overdue: int = 0
    unapplied_credit: Decimal = ZERO  # note di credito non ancora attribuite a rate
    has_pending_match: bool = False

    @property
    def gross(self) -> Decimal:
        return self.overdue + self.not_due + self.undated

    @property
    def net(self) -> Decimal:
        return self.gross - self.unapplied_credit


def _allocated_as_of(tenant_id: int, as_of: date):
    tx = aliased(BankTransaction)
    cn = aliased(Invoice)
    reversal = aliased(ReconciliationResult)
    returned = aliased(BankTransaction)
    source_date = func.coalesce(tx.booking_date, cn.issue_date)
    # Data dell'annullamento: insoluto RiBa (data contabile dell'addebito) o decisione manuale.
    cancel_date = func.coalesce(
        returned.booking_date, func.date(func.timezone("Europe/Rome", Allocation.cancelled_at))
    )
    counts = and_(
        source_date <= as_of,
        (Allocation.status == AllocationStatus.CONFIRMED)
        | ((Allocation.status == AllocationStatus.CANCELLED) & (cancel_date > as_of)),
    )
    pending = and_(Allocation.status == AllocationStatus.PROPOSED, source_date <= as_of)
    return (
        select(
            Allocation.installment_id,
            func.coalesce(func.sum(Allocation.amount).filter(counts), 0).label("allocated"),
            func.coalesce(func.sum(Allocation.amount).filter(pending), 0).label("pending"),
        )
        .outerjoin(
            tx, (tx.tenant_id == Allocation.tenant_id) & (tx.id == Allocation.bank_transaction_id)
        )
        .outerjoin(
            cn, (cn.tenant_id == Allocation.tenant_id) & (cn.id == Allocation.credit_note_id)
        )
        .outerjoin(
            reversal,
            (reversal.tenant_id == Allocation.tenant_id)
            & (reversal.bank_transaction_id == Allocation.bank_transaction_id)
            & (reversal.outcome == ReconciliationOutcome.REVERSED),
        )
        .outerjoin(
            returned,
            (returned.tenant_id == reversal.tenant_id)
            & (returned.id == reversal.related_transaction_id),
        )
        .where(Allocation.tenant_id == tenant_id)
        .group_by(Allocation.installment_id)
        .subquery()
    )


def installment_lines(
    session: Session,
    cfg: TenantConfig,
    tenant_id: int,
    as_of: date,
    customer_id: int | None = None,
    open_only: bool = False,
    payments_as_of: date | None = None,
) -> list[InstallmentLine]:
    """Rate delle fatture emesse entro `as_of`; ritardo contato a `as_of`.

    Gli incassi contano fino a `payments_as_of` (predefinito: `as_of`).
    """
    cal = get_calendar("IT", cfg.scheduling.holidays_subdivision)
    alloc = _allocated_as_of(tenant_id, as_of if payments_as_of is None else payments_as_of)
    allocated_sql = func.coalesce(alloc.c.allocated, 0)
    # Colonne, non oggetti ORM: con decine di migliaia di rate costruirli era metà del tempo.
    query = (
        select(
            Installment.id, Installment.invoice_id, Invoice.customer_id, Invoice.document_type,
            Invoice.number, Invoice.issue_date, Installment.seq, Installment.due_date,
            Installment.due_date_source, Installment.payment_method, Installment.amount,
            allocated_sql, alloc.c.pending,
        )
        .join(
            Invoice,
            (Invoice.tenant_id == Installment.tenant_id) & (Invoice.id == Installment.invoice_id),
        )
        .outerjoin(alloc, alloc.c.installment_id == Installment.id)
        .where(Installment.tenant_id == tenant_id, Invoice.issue_date <= as_of)
        .order_by(
            Invoice.customer_id,
            Installment.due_date.asc().nulls_last(),
            Invoice.number,
            Installment.seq,
        )
    )  # fmt: skip
    if customer_id is not None:
        query = query.where(Invoice.customer_id == customer_id)
    if open_only:  # le pagate le scarta il database (stesso calcolo del residuo qui sotto)
        query = query.where(Installment.amount - allocated_sql > 0)
    thresholds = cfg.scheduling.aging_buckets
    effective_of: dict[date, date] = {}  # molte rate scadono lo stesso giorno
    lines = []
    for (inst_id, invoice_id, cust_id, doc_type, number, issue_date, seq, due, due_source,
         method, amount, allocated, pending) in session.execute(query):  # fmt: skip
        allocated = Decimal(allocated)
        residual = amount - allocated
        if due is None:
            effective = days = None
        else:
            effective = effective_of.get(due)
            if effective is None:
                effective = effective_of[due] = cal.effective_due_date(due)
            days = (as_of - effective).days
        lines.append(
            InstallmentLine(
                installment_id=inst_id,
                invoice_id=invoice_id,
                customer_id=cust_id,
                document_type=doc_type,
                number=number,
                issue_date=issue_date,
                seq=seq,
                due_date=due,
                effective_due_date=effective,
                due_date_source=due_source,
                payment_method=method,
                amount=amount,
                allocated=allocated,
                residual=residual,
                pending=Decimal(pending or 0),
                days_overdue=max(days, 0) if days is not None else None,
                bucket=bucket_for(days, thresholds) if residual > 0 else "pagata",
            )
        )
    return lines


def unapplied_credits(session: Session, tenant_id: int, as_of: date) -> dict[int, Decimal]:
    """Credito delle note di credito emesse entro la data e non attribuito a rate, per cliente."""
    used = (
        select(Allocation.credit_note_id, func.sum(Allocation.amount).label("used"))
        .where(Allocation.tenant_id == tenant_id, Allocation.status == AllocationStatus.CONFIRMED)
        .group_by(Allocation.credit_note_id)
        .subquery()
    )
    rows = session.execute(
        select(Invoice.customer_id, func.sum(Invoice.total_amount - func.coalesce(used.c.used, 0)))
        .outerjoin(used, used.c.credit_note_id == Invoice.id)
        .where(
            Invoice.tenant_id == tenant_id,
            Invoice.document_type.in_(CREDIT_NOTE_TYPES),
            Invoice.issue_date <= as_of,
        )
        .group_by(Invoice.customer_id)
    )
    return {cid: Decimal(v) for cid, v in rows if v and v > 0}


def customer_balances(
    session: Session, cfg: TenantConfig, tenant_id: int, as_of: date
) -> list[CustomerBalance]:
    customers = {
        c.id: c for c in session.scalars(select(Customer).where(Customer.tenant_id == tenant_id))
    }
    labels = bucket_labels(cfg.scheduling.aging_buckets)
    balances: dict[int, CustomerBalance] = {}

    def get(cid: int) -> CustomerBalance:
        if cid not in balances:
            c = customers[cid]
            balances[cid] = CustomerBalance(
                cid, c.erp_code, c.legal_name, buckets=dict.fromkeys(labels, ZERO)
            )
        return balances[cid]

    for line in installment_lines(session, cfg, tenant_id, as_of, open_only=True):
        b = get(line.customer_id)
        if line.pending > 0:
            b.has_pending_match = True
        if line.bucket == UNDATED:
            b.undated += line.residual
            continue
        b.buckets[line.bucket] += line.residual
        if line.bucket == NOT_DUE:
            b.not_due += line.residual
        else:
            b.overdue += line.residual
            # scaduta: i giorni di ritardo ci sono sempre
            if line.days_overdue is not None and line.days_overdue > b.max_days_overdue:
                b.max_days_overdue = line.days_overdue
                b.oldest_overdue_due = line.due_date
    for cid, credit in unapplied_credits(session, tenant_id, as_of).items():
        get(cid).unapplied_credit = credit
    return sorted(balances.values(), key=lambda b: (-b.overdue, b.legal_name))


def totals_by_bucket(balances: list[CustomerBalance]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for b in balances:
        for label, amount in b.buckets.items():
            out[label] += amount
        out[UNDATED] += b.undated
        out["credito_disponibile"] += b.unapplied_credit
    return dict(out)
