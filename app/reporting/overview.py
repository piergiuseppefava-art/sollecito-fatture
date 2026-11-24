"""Numeri della panoramica (Fase 10): crediti, anzianità, clienti, DSO, andamento mensile.

Tutto calcolato alla data di lavoro (`as_of`), con gli incassi registrati fino a quel giorno:
la stessa funzione serve al lavoro quotidiano e alla demo su una data simulata.

Due misure dei tempi di incasso, perché rispondono a domande diverse:
- **DSO** (days sales outstanding): crediti aperti / fatturato degli ultimi 90 giorni × 90.
  Quanti giorni di fatturato sono ancora da incassare.
- **Giorni medi di incasso**: per le fatture saldate negli ultimi 90 giorni, media dei giorni
  tra emissione e ultimo pagamento; con il **ritardo medio** rispetto alla scadenza.
"""

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import Allocation, BankTransaction, Installment, Invoice
from app.models.enums import CREDIT_NOTE_TYPES, AllocationStatus
from app.receivables.aging import (
    NOT_DUE,
    UNDATED,
    CustomerBalance,
    bucket_labels,
    customer_balances,
    installment_lines,
)

ZERO = Decimal("0.00")
WINDOW_DAYS = 90


@dataclass
class MonthPoint:
    month: date  # primo giorno del mese
    invoiced: Decimal  # fatture emesse nel mese, al netto delle note di credito
    collected: Decimal  # incassi bancari abbinati a fatture, per data contabile
    overdue_end: Decimal  # scaduto all'ultimo giorno del mese (o alla data di lavoro)


@dataclass
class Overview:
    as_of: date
    overdue: Decimal
    not_due: Decimal
    undated: Decimal
    unapplied_credit: Decimal
    buckets: dict[str, Decimal]  # fasce di scaduto (senza "a scadere")
    top: list[CustomerBalance]
    customers_overdue: int
    dso: Decimal | None
    invoiced_window: Decimal
    days_to_pay: Decimal | None
    days_late: Decimal | None
    paid_invoices_window: int
    trend: list[MonthPoint] = field(default_factory=list)

    @property
    def open_total(self) -> Decimal:
        return self.overdue + self.not_due + self.undated


def _invoiced(session: Session, tenant_id: int, start: date, end: date) -> Decimal:
    """Fatturato tra due date (incluse), al netto delle note di credito."""
    sign = case((Invoice.document_type.in_(CREDIT_NOTE_TYPES), -1), else_=1)
    value = session.scalar(
        select(func.coalesce(func.sum(sign * Invoice.total_amount), 0)).where(
            Invoice.tenant_id == tenant_id, Invoice.issue_date.between(start, end)
        )
    )
    return Decimal(value).quantize(Decimal("0.01"))


def _collected(session: Session, tenant_id: int, start: date, end: date) -> Decimal:
    value = session.scalar(
        select(func.coalesce(func.sum(Allocation.amount), 0))
        .join(
            BankTransaction,
            (BankTransaction.tenant_id == Allocation.tenant_id)
            & (BankTransaction.id == Allocation.bank_transaction_id),
        )
        .where(
            Allocation.tenant_id == tenant_id,
            Allocation.status == AllocationStatus.CONFIRMED,
            BankTransaction.booking_date.between(start, end),
        )
    )
    return Decimal(value).quantize(Decimal("0.01"))


def _payment_times(
    session: Session, tenant_id: int, as_of: date
) -> tuple[Decimal | None, Decimal | None, int]:
    """Fatture saldate (allocazioni confermate) con l'ultimo pagamento negli ultimi 90 giorni:
    (giorni medi emissione -> pagamento, ritardo medio sulla scadenza, numero di fatture)."""
    tx = BankTransaction
    cn = Invoice.__table__.alias("nota")
    paid_on = func.coalesce(tx.booking_date, cn.c.issue_date)
    per_installment = (
        select(
            Installment.id.label("installment_id"),
            Installment.invoice_id,
            Installment.amount,
            Installment.due_date,
            func.sum(Allocation.amount).label("allocated"),
            func.max(paid_on).label("paid_on"),
        )
        .join(
            Allocation,
            (Allocation.tenant_id == Installment.tenant_id)
            & (Allocation.installment_id == Installment.id),
        )
        .outerjoin(
            tx, (tx.tenant_id == Allocation.tenant_id) & (tx.id == Allocation.bank_transaction_id)
        )
        .outerjoin(
            cn,
            (cn.c.tenant_id == Allocation.tenant_id) & (cn.c.id == Allocation.credit_note_id),
        )
        .where(
            Installment.tenant_id == tenant_id,
            Allocation.status == AllocationStatus.CONFIRMED,
            paid_on <= as_of,
        )
        .group_by(Installment.id)
        .subquery()
    )
    per_invoice = (
        select(
            Invoice.id,
            Invoice.issue_date,
            Invoice.total_amount,
            func.sum(per_installment.c.allocated).label("allocated"),
            func.max(per_installment.c.paid_on).label("paid_on"),
            func.max(per_installment.c.due_date).label("due_date"),
        )
        .join(per_installment, per_installment.c.invoice_id == Invoice.id)
        .where(Invoice.tenant_id == tenant_id, Invoice.document_type.not_in(CREDIT_NOTE_TYPES))
        .group_by(Invoice.id)
        .subquery()
    )
    start = as_of - timedelta(days=WINDOW_DAYS - 1)
    row = session.execute(
        select(
            func.avg(per_invoice.c.paid_on - per_invoice.c.issue_date),
            func.avg(func.greatest(per_invoice.c.paid_on - per_invoice.c.due_date, 0)),
            func.count(),
        ).where(
            per_invoice.c.allocated >= per_invoice.c.total_amount,
            per_invoice.c.paid_on.between(start, as_of),
        )
    ).one()
    to_pay, late, count = row
    as_dec = lambda v: Decimal(v).quantize(Decimal("0.1")) if v is not None else None  # noqa: E731
    return as_dec(to_pay), as_dec(late), int(count or 0)


def _overdue_at(session: Session, cfg: TenantConfig, tenant_id: int, day: date) -> Decimal:
    return sum(
        (
            x.residual
            for x in installment_lines(session, cfg, tenant_id, day, open_only=True)
            if x.days_overdue and x.document_type not in CREDIT_NOTE_TYPES
        ),
        ZERO,
    )


def month_starts(as_of: date, months: int) -> list[date]:
    out, y, m = [], as_of.year, as_of.month
    for _ in range(months):
        out.append(date(y, m, 1))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return list(reversed(out))


def trend(session: Session, cfg: TenantConfig, tenant_id: int, as_of: date,
          months: int = 12) -> list[MonthPoint]:  # fmt: skip
    first = session.scalar(
        select(func.min(Invoice.issue_date)).where(Invoice.tenant_id == tenant_id)
    )
    points = []
    for start in month_starts(as_of, months):
        end = min(date(start.year, start.month, calendar.monthrange(start.year, start.month)[1]),
                  as_of)  # fmt: skip
        if first is None or end < first:
            continue
        points.append(
            MonthPoint(
                month=start,
                invoiced=_invoiced(session, tenant_id, start, end),
                collected=_collected(session, tenant_id, start, end),
                overdue_end=_overdue_at(session, cfg, tenant_id, end),
            )
        )
    return points


def overview(session: Session, cfg: TenantConfig, tenant_id: int, as_of: date,
             top_n: int = 10, months: int = 12) -> Overview:  # fmt: skip
    balances = customer_balances(session, cfg, tenant_id, as_of)
    labels = [b for b in bucket_labels(cfg.scheduling.aging_buckets) if b != NOT_DUE]
    buckets = dict.fromkeys(labels, ZERO)
    for b in balances:
        for label in labels:
            buckets[label] += b.buckets.get(label, ZERO)
    overdue = sum((b.overdue for b in balances), ZERO)
    not_due = sum((b.not_due for b in balances), ZERO)
    undated = sum((b.undated for b in balances), ZERO)
    credit = sum((b.unapplied_credit for b in balances), ZERO)
    start = as_of - timedelta(days=WINDOW_DAYS - 1)
    invoiced = _invoiced(session, tenant_id, start, as_of)
    open_net = overdue + not_due + undated - credit
    dso = (open_net / invoiced * WINDOW_DAYS).quantize(Decimal("0.1")) if invoiced > 0 else None
    to_pay, late, paid = _payment_times(session, tenant_id, as_of)
    return Overview(
        as_of=as_of,
        overdue=overdue,
        not_due=not_due,
        undated=undated,
        unapplied_credit=credit,
        buckets=buckets,
        top=[b for b in balances if b.overdue > 0][:top_n],
        customers_overdue=sum(1 for b in balances if b.overdue > 0),
        dso=dso,
        invoiced_window=invoiced,
        days_to_pay=to_pay,
        days_late=late,
        paid_invoices_window=paid,
        trend=trend(session, cfg, tenant_id, as_of, months),
    )


__all__ = ["UNDATED", "MonthPoint", "Overview", "month_starts", "overview", "trend"]
