"""Report: numeri e serie di un periodo, per tutta l'azienda o per un cliente.

Definizioni (tutte calcolate dal codice, importi in Decimal):
- **Fatturato**: fatture emesse nel periodo, al netto delle note di credito.
- **Incassato**: incassi bancari abbinati (allocazioni confermate) con data contabile nel periodo.
- **Insoluto / scaduto**: residuo delle rate aperte all'ultimo giorno del periodo.
- **Tempo medio di incasso**: fatture saldate con l'ultimo pagamento nel periodo; giorni tra
  emissione e ultimo pagamento, e ritardo medio sulla scadenza (0 se pagata in tempo).
- **Tasso di recupero**: fatture con almeno un sollecito eseguito nel periodo che a fine periodo
  sono pagate per intero.
- **Solleciti per fattura**: in media, quanti solleciti del periodo ha ricevuto ogni fattura
  sollecitata (un sollecito che elenca tre fatture conta per ciascuna).
- **Pagate senza sollecito**: fatture saldate nel periodo senza solleciti prima del pagamento.

I solleciti contati sono quelli eseguiti (email o PEC inviate, attività fatte), non i preavvisi
né gli avvisi di ringraziamento.
"""

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import (
    Allocation,
    BankTransaction,
    DunningAction,
    DunningActionItem,
    Installment,
    Invoice,
)
from app.models.enums import CREDIT_NOTE_TYPES, ActionKind, ActionStatus, AllocationStatus
from app.receivables.aging import NOT_DUE, UNDATED, bucket_labels, installment_lines
from app.reporting.dunning import level_name
from app.reporting.invoices import customer_names

ZERO = Decimal("0.00")
MAX_MONTHS = 24
DUNNING_KINDS = (ActionKind.MESSAGE, ActionKind.TASK)


def month_end(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def months_between(start: date, end: date) -> list[date]:
    out, d = [], start.replace(day=1)
    while d <= end:
        out.append(d)
        d = (d + timedelta(days=32)).replace(day=1)
    return out


@dataclass
class MonthRow:
    month: date
    invoiced: Decimal
    collected: Decimal
    overdue_end: Decimal
    partial: bool  # mese tagliato dal periodo (primo o ultimo)


@dataclass
class TopCustomer:
    customer_id: int
    name: str
    overdue: Decimal
    outstanding: Decimal
    max_days: int
    dunning: int  # solleciti eseguiti nel periodo
    average_delay: Decimal | None  # ritardo medio dei pagamenti del periodo


@dataclass
class LevelRow:
    level: str
    label: str
    rank: int
    done: int  # solleciti eseguiti nel periodo
    paid: int  # ... con tutte le rate pagate a fine periodo


@dataclass
class Report:
    start: date
    end: date
    customer_id: int | None
    invoiced: Decimal = ZERO
    invoices_issued: int = 0
    collected: Decimal = ZERO
    outstanding: Decimal = ZERO
    overdue: Decimal = ZERO
    days_to_pay: Decimal | None = None
    days_late: Decimal | None = None
    paid_invoices: int = 0
    dunned_invoices: int = 0
    recovered_invoices: int = 0
    dunning_done: int = 0
    dunning_mentions: int = 0  # coppie sollecito-fattura
    paid_without_dunning: int = 0
    months: list[MonthRow] = field(default_factory=list)
    buckets: list[tuple[str, Decimal]] = field(default_factory=list)
    top: list[TopCustomer] = field(default_factory=list)
    levels: list[LevelRow] = field(default_factory=list)

    @property
    def recovery_pct(self) -> Decimal | None:
        if not self.dunned_invoices:
            return None
        return (Decimal(self.recovered_invoices) * 100 / self.dunned_invoices).quantize(
            Decimal("0.1"))  # fmt: skip

    @property
    def dunning_per_invoice(self) -> Decimal | None:
        if not self.dunned_invoices:
            return None
        return (Decimal(self.dunning_mentions) / self.dunned_invoices).quantize(Decimal("0.1"))

    @property
    def without_dunning_pct(self) -> Decimal | None:
        if not self.paid_invoices:
            return None
        return (Decimal(self.paid_without_dunning) * 100 / self.paid_invoices).quantize(
            Decimal("0.1"))  # fmt: skip


def _invoiced(session, tenant_id, start, end, customer_id) -> tuple[Decimal, int]:
    sign = case((Invoice.document_type.in_(CREDIT_NOTE_TYPES), -1), else_=1)
    q = select(func.coalesce(func.sum(sign * Invoice.total_amount), 0),
               func.count().filter(Invoice.document_type.not_in(CREDIT_NOTE_TYPES))).where(
        Invoice.tenant_id == tenant_id, Invoice.issue_date.between(start, end))  # fmt: skip
    if customer_id:
        q = q.where(Invoice.customer_id == customer_id)
    total, count = session.execute(q).one()
    return Decimal(total).quantize(Decimal("0.01")), int(count or 0)


def _collected_by_month(session, tenant_id, start, end, customer_id) -> dict[date, Decimal]:
    month = func.date_trunc("month", BankTransaction.booking_date)
    q = (
        select(month, func.sum(Allocation.amount))
        .join(BankTransaction, (BankTransaction.tenant_id == Allocation.tenant_id)
              & (BankTransaction.id == Allocation.bank_transaction_id))
        .join(Installment, Installment.id == Allocation.installment_id)
        .join(Invoice, Invoice.id == Installment.invoice_id)
        .where(Allocation.tenant_id == tenant_id, Allocation.status == AllocationStatus.CONFIRMED,
               BankTransaction.booking_date.between(start, end))
        .group_by(month)
    )  # fmt: skip
    if customer_id:
        q = q.where(Invoice.customer_id == customer_id)
    return {m.date(): Decimal(v) for m, v in session.execute(q)}


def _invoiced_by_month(session, tenant_id, start, end, customer_id) -> dict[date, Decimal]:
    sign = case((Invoice.document_type.in_(CREDIT_NOTE_TYPES), -1), else_=1)
    month = func.date_trunc("month", Invoice.issue_date)
    q = (select(month, func.sum(sign * Invoice.total_amount))
         .where(Invoice.tenant_id == tenant_id, Invoice.issue_date.between(start, end))
         .group_by(month))  # fmt: skip
    if customer_id:
        q = q.where(Invoice.customer_id == customer_id)
    return {m.date(): Decimal(v) for m, v in session.execute(q)}


@dataclass
class PaidInvoice:
    invoice_id: int
    customer_id: int
    issue_date: date
    due_date: date | None
    paid_on: date


def _paid_invoices(session, tenant_id, end, customer_id) -> list[PaidInvoice]:
    """Fatture saldate per intero entro `end`, con la data dell'ultimo pagamento."""
    tx = BankTransaction
    cn = Invoice.__table__.alias("nota")
    paid_on = func.coalesce(tx.booking_date, cn.c.issue_date)
    per_installment = (
        select(Installment.invoice_id, Installment.due_date,
               func.sum(Allocation.amount).label("allocated"), func.max(paid_on).label("paid_on"))
        .join(Allocation, (Allocation.tenant_id == Installment.tenant_id)
              & (Allocation.installment_id == Installment.id))
        .outerjoin(tx, (tx.tenant_id == Allocation.tenant_id)
                   & (tx.id == Allocation.bank_transaction_id))
        .outerjoin(cn, (cn.c.tenant_id == Allocation.tenant_id)
                   & (cn.c.id == Allocation.credit_note_id))
        .where(Installment.tenant_id == tenant_id, Allocation.status == AllocationStatus.CONFIRMED,
               paid_on <= end)
        .group_by(Installment.id)
        .subquery()
    )  # fmt: skip
    q = (
        select(Invoice.id, Invoice.customer_id, Invoice.issue_date,
               func.max(per_installment.c.due_date), func.max(per_installment.c.paid_on))
        .join(per_installment, per_installment.c.invoice_id == Invoice.id)
        .where(Invoice.tenant_id == tenant_id, Invoice.document_type.not_in(CREDIT_NOTE_TYPES))
        .group_by(Invoice.id)
        .having(func.sum(per_installment.c.allocated) >= Invoice.total_amount)
    )  # fmt: skip
    if customer_id:
        q = q.where(Invoice.customer_id == customer_id)
    return [PaidInvoice(*row) for row in session.execute(q)]


def _dunning(session, tenant_id, start, end, customer_id):
    """Solleciti eseguiti nel periodo: (azione, insieme di fatture, insieme di rate)."""
    q = (
        select(DunningAction, Installment.invoice_id, Installment.id)
        .join(DunningActionItem, (DunningActionItem.tenant_id == DunningAction.tenant_id)
              & (DunningActionItem.action_id == DunningAction.id))
        .join(Installment, (Installment.tenant_id == DunningActionItem.tenant_id)
              & (Installment.id == DunningActionItem.installment_id))
        .where(DunningAction.tenant_id == tenant_id, DunningAction.kind.in_(DUNNING_KINDS),
               DunningAction.status == ActionStatus.DONE,
               DunningAction.planned_on.between(start, end))
    )  # fmt: skip
    if customer_id:
        q = q.where(DunningAction.customer_id == customer_id)
    actions: dict[int, tuple[DunningAction, set[int], set[int]]] = {}
    for action, invoice_id, installment_id in session.execute(q):
        entry = actions.setdefault(action.id, (action, set(), set()))
        entry[1].add(invoice_id)
        entry[2].add(installment_id)
    return list(actions.values())


def _first_dunning(session, tenant_id, end, customer_id) -> dict[int, date]:
    """Primo sollecito eseguito per fattura, fino a `end`."""
    q = (
        select(Installment.invoice_id, func.min(DunningAction.planned_on))
        .join(DunningActionItem, (DunningActionItem.tenant_id == Installment.tenant_id)
              & (DunningActionItem.installment_id == Installment.id))
        .join(DunningAction, (DunningAction.tenant_id == DunningActionItem.tenant_id)
              & (DunningAction.id == DunningActionItem.action_id))
        .where(Installment.tenant_id == tenant_id, DunningAction.kind.in_(DUNNING_KINDS),
               DunningAction.status == ActionStatus.DONE, DunningAction.planned_on <= end)
        .group_by(Installment.invoice_id)
    )  # fmt: skip
    if customer_id:
        q = q.where(DunningAction.customer_id == customer_id)
    return {a: b for a, b in session.execute(q)}


def _avg(values: list[int]) -> Decimal | None:
    if not values:
        return None
    return (Decimal(sum(values)) / len(values)).quantize(Decimal("0.1"))


def build(session: Session, cfg: TenantConfig, tenant_id: int, start: date, end: date,
          customer_id: int | None = None, top_n: int = 10) -> Report:  # fmt: skip
    """`end` non oltre la data di lavoro (lo decide chi chiama)."""
    r = Report(start, end, customer_id)
    r.invoiced, r.invoices_issued = _invoiced(session, tenant_id, start, end, customer_id)

    # rate a fine periodo: insoluto, scaduto, fasce, clienti
    lines = [x for x in installment_lines(session, cfg, tenant_id, end, customer_id=customer_id)
             if x.document_type not in CREDIT_NOTE_TYPES]  # fmt: skip
    residual_at_end = {x.installment_id: x.residual for x in lines}
    open_lines = [x for x in lines if x.residual > 0]
    r.outstanding = sum((x.residual for x in open_lines), ZERO)
    r.overdue = sum((x.residual for x in open_lines if x.days_overdue), ZERO)
    labels = [b for b in bucket_labels(cfg.scheduling.aging_buckets) if b != NOT_DUE]
    buckets = dict.fromkeys(labels, ZERO)
    for x in open_lines:
        if x.bucket in buckets:
            buckets[x.bucket] += x.residual
    r.buckets = list(buckets.items())

    # pagamenti
    paid = _paid_invoices(session, tenant_id, end, customer_id)
    in_period = [p for p in paid if start <= p.paid_on <= end]
    r.paid_invoices = len(in_period)
    r.days_to_pay = _avg([(p.paid_on - p.issue_date).days for p in in_period])
    r.days_late = _avg([max((p.paid_on - p.due_date).days, 0) for p in in_period if p.due_date])
    first_dunned = _first_dunning(session, tenant_id, end, customer_id)
    r.paid_without_dunning = sum(
        1
        for p in in_period
        if p.invoice_id not in first_dunned or first_dunned[p.invoice_id] > p.paid_on
    )

    # solleciti
    done = _dunning(session, tenant_id, start, end, customer_id)
    dunned = set().union(*(invoices for _, invoices, _ in done)) if done else set()
    fully_paid = {p.invoice_id for p in paid}
    r.dunning_done = len(done)
    r.dunning_mentions = sum(len(invoices) for _, invoices, _ in done)
    r.dunned_invoices = len(dunned)
    r.recovered_invoices = len(dunned & fully_paid)
    order = {lv.level: i for i, lv in enumerate(cfg.dunning.escalation)}
    by_level: dict[str, LevelRow] = {}
    for action, _, installments in done:
        row = by_level.setdefault(action.level, LevelRow(
            action.level, level_name(action.level), order.get(action.level, 99), 0, 0))  # fmt: skip
        row.done += 1
        if all(residual_at_end.get(i, ZERO) <= 0 for i in installments):
            row.paid += 1
    r.levels = sorted(by_level.values(), key=lambda x: (x.rank, x.label))

    # mesi
    first = session.scalar(select(func.min(Invoice.issue_date)).where(
        Invoice.tenant_id == tenant_id))  # fmt: skip
    months = [m for m in months_between(start, end) if first and month_end(m) >= first]
    months = months[-MAX_MONTHS:]
    invoiced = _invoiced_by_month(session, tenant_id, start, end, customer_id)
    collected = _collected_by_month(session, tenant_id, start, end, customer_id)
    r.collected = sum(collected.values(), ZERO).quantize(Decimal("0.01"))
    for m in months:
        last = min(month_end(m), end)
        overdue_end = r.overdue if last == end else sum(
            (x.residual for x in installment_lines(session, cfg, tenant_id, last,
                                                   customer_id=customer_id, open_only=True)
             if x.days_overdue and x.document_type not in CREDIT_NOTE_TYPES), ZERO)  # fmt: skip
        r.months.append(MonthRow(m, invoiced.get(m, ZERO), collected.get(m, ZERO), overdue_end,
                                 partial=m < start or last < month_end(m)))  # fmt: skip

    # clienti più insolventi (solo senza filtro cliente)
    if customer_id is None:
        names = customer_names(session, tenant_id)
        per: dict[int, list] = defaultdict(lambda: [ZERO, ZERO, 0])
        for x in open_lines:
            acc = per[x.customer_id]
            acc[1] += x.residual
            if x.days_overdue:
                acc[0] += x.residual
                acc[2] = max(acc[2], x.days_overdue)
        dunning_count: dict[int, int] = defaultdict(int)
        for action, _, _ in done:
            dunning_count[action.customer_id] += 1
        delays: dict[int, list[int]] = defaultdict(list)
        for p in in_period:
            if p.due_date:
                delays[p.customer_id].append(max((p.paid_on - p.due_date).days, 0))
        ranked = sorted(((cid, v) for cid, v in per.items() if v[0] > 0),
                        key=lambda kv: kv[1][0], reverse=True)[:top_n]  # fmt: skip
        r.top = [TopCustomer(cid, names.get(cid, "?"), v[0], v[1], v[2], dunning_count[cid],
                             _avg(delays[cid])) for cid, v in ranked]  # fmt: skip
    return r


__all__ = ["UNDATED", "LevelRow", "MonthRow", "Report", "TopCustomer", "build"]
