"""Numeri della dashboard web, tutti alla data di lavoro.

- **Da incassare**: residuo di tutte le fatture (scaduto, a scadere, senza scadenza).
- **Fatture scadute**: fatture con almeno una rata aperta scaduta.
- **Insoluti**: importo scaduto e non pagato.
- **Solleciti inviati**: email e PEC eseguite negli ultimi 30 giorni.
- **Incassato nel mese**: incassi abbinati dal primo del mese alla data di lavoro.
- **Fatture recuperate** (decisione dell'utente del 2026-12-05): delle fatture sollecitate negli
  ultimi 90 giorni, quante sono state poi pagate per intero.

Il confronto è con il periodo precedente della stessa lunghezza: 30 giorni prima per le
fotografie (da incassare, scadute, insoluti), gli stessi giorni del mese prima per gli incassi,
i 30 o 90 giorni precedenti per solleciti e recuperate. Le serie dei grafici vanno per mese;
l'ultimo mese è fino alla data di lavoro. Gli importi restano Decimal.
"""

import calendar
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
    DunningAction,
    DunningActionItem,
    Installment,
    Invoice,
    Message,
)
from app.models.enums import (
    CREDIT_NOTE_TYPES,
    ActionKind,
    ActionStatus,
    AllocationStatus,
    MessageDirection,
)
from app.receivables.aging import installment_lines
from app.reporting.invoices import (
    DISPUTED,
    DUNNED,
    OVERDUE,
    STATUSES,
    InvoiceRow,
    customer_names,
    invoice_rows,
    level_name,
)
from app.reporting.overview import _collected, month_starts

ZERO = Decimal("0.00")
MONTHS_SHORT = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov",
                "dic"]  # fmt: skip


def month_end(start: date, cap: date) -> date:
    return min(date(start.year, start.month, calendar.monthrange(start.year, start.month)[1]), cap)


def month_label(start: date) -> str:
    return f"{MONTHS_SHORT[start.month - 1]} {start:%y}"


def same_day_previous_month(day: date) -> date:
    y, m = (day.year - 1, 12) if day.month == 1 else (day.year, day.month - 1)
    return date(y, m, min(day.day, calendar.monthrange(y, m)[1]))


# --- fotografie a una data --------------------------------------------------------------------


@dataclass
class Snapshot:
    open_total: Decimal
    overdue: Decimal
    overdue_invoices: int


def snapshot(session: Session, cfg: TenantConfig, tenant_id: int, day: date) -> Snapshot:
    open_total = overdue = ZERO
    late: set[int] = set()
    for x in installment_lines(session, cfg, tenant_id, day, open_only=True):
        if x.document_type in CREDIT_NOTE_TYPES:
            continue
        open_total += x.residual
        if x.days_overdue:
            overdue += x.residual
            late.add(x.invoice_id)
    return Snapshot(open_total, overdue, len(late))


def sent_dunning(session: Session, tenant_id: int, start: date, end: date) -> int:
    return session.scalar(
        select(func.count(DunningAction.id)).where(
            DunningAction.tenant_id == tenant_id, DunningAction.kind == ActionKind.MESSAGE,
            DunningAction.status == ActionStatus.DONE,
            DunningAction.planned_on.between(start, end))
    ) or 0  # fmt: skip


def recovered_share(
    session: Session, cfg: TenantConfig, tenant_id: int, day: date,
    rows: list[InvoiceRow] | None = None,
) -> tuple[Decimal | None, int]:  # fmt: skip
    """Quota delle fatture sollecitate negli ultimi 90 giorni ora pagate per intero."""
    start = day - timedelta(days=89)
    dunned = set(session.scalars(
        select(Installment.invoice_id)
        .join(DunningActionItem, (DunningActionItem.tenant_id == Installment.tenant_id)
              & (DunningActionItem.installment_id == Installment.id))
        .join(DunningAction, (DunningAction.tenant_id == DunningActionItem.tenant_id)
              & (DunningAction.id == DunningActionItem.action_id))
        .where(Installment.tenant_id == tenant_id, DunningAction.kind == ActionKind.MESSAGE,
               DunningAction.status == ActionStatus.DONE,
               DunningAction.planned_on.between(start, day))
    ))  # fmt: skip
    if not dunned:
        return None, 0
    if rows is None:
        rows = invoice_rows(session, cfg, tenant_id, day)
    paid = sum(1 for r in rows if r.invoice_id in dunned and not r.is_open)
    return (Decimal(paid) * 100 / len(dunned)).quantize(Decimal("0.1")), len(dunned)


# --- indicatori -------------------------------------------------------------------------------


@dataclass
class Kpi:
    key: str
    label: str
    value: Decimal | int | None
    previous: Decimal | int | None
    unit: str  # eur · count · pct
    up_is_good: bool | None  # None: né bene né male (cresce il fatturato, cresce il credito)
    compared_to: str
    spark: list[Decimal | int] = field(default_factory=list)
    spark_label: str = ""
    note: str = ""

    @property
    def delta(self) -> Decimal | None:
        if self.value is None or self.previous is None:
            return None
        return Decimal(self.value) - Decimal(self.previous)

    @property
    def delta_pct(self) -> Decimal | None:
        if self.delta is None or not self.previous:
            return None
        return (self.delta * 100 / Decimal(self.previous)).quantize(Decimal("0.1"))

    @property
    def tone(self) -> str:
        d = self.delta
        if d is None or d == 0 or self.up_is_good is None:
            return "flat"
        return "good" if (d > 0) == self.up_is_good else "bad"


@dataclass
class MonthBar:
    month: date
    label: str
    value: Decimal | int
    partial: bool  # mese in corso: fino alla data di lavoro


@dataclass
class StatusCount:
    status: str
    count: int
    residual: Decimal
    total: Decimal


@dataclass
class Activity:
    on: date
    kind: str  # sollecito · incasso · scadenza · risposta
    title: str
    who: str
    amount: Decimal | None = None
    href: str | None = None


@dataclass
class Dashboard:
    day: date
    kpis: list[Kpi]
    collected: list[MonthBar]
    overdue_trend: list[MonthBar]
    statuses: list[StatusCount]
    dunning_sent: list[MonthBar]
    recovered_amount: list[MonthBar]
    attention: list[InvoiceRow]
    activity: list[Activity]
    issued_since: date


def _recovered_by_month(session: Session, tenant_id: int, months: list[date],
                        day: date) -> dict[date, Decimal]:  # fmt: skip
    """Incassi abbinati, per mese contabile, a rate già sollecitate prima del pagamento."""
    first_dunned = (
        select(DunningActionItem.installment_id, func.min(DunningAction.planned_on).label("on"))
        .join(DunningAction, (DunningAction.tenant_id == DunningActionItem.tenant_id)
              & (DunningAction.id == DunningActionItem.action_id))
        .where(DunningAction.tenant_id == tenant_id, DunningAction.kind == ActionKind.MESSAGE,
               DunningAction.status == ActionStatus.DONE)
        .group_by(DunningActionItem.installment_id)
        .subquery()
    )  # fmt: skip
    rows = session.execute(
        select(BankTransaction.booking_date, Allocation.amount)
        .join(BankTransaction, (BankTransaction.tenant_id == Allocation.tenant_id)
              & (BankTransaction.id == Allocation.bank_transaction_id))
        .join(first_dunned, first_dunned.c.installment_id == Allocation.installment_id)
        .where(Allocation.tenant_id == tenant_id, Allocation.status == AllocationStatus.CONFIRMED,
               BankTransaction.booking_date >= first_dunned.c.on,
               BankTransaction.booking_date.between(months[0], day))
    ).all()  # fmt: skip
    out: dict[date, Decimal] = defaultdict(lambda: ZERO)
    for booked, amount in rows:
        out[date(booked.year, booked.month, 1)] += amount
    return out


def dashboard(session: Session, cfg: TenantConfig, tenant_id: int, day: date) -> Dashboard:
    rows = invoice_rows(session, cfg, tenant_id, day)
    now = snapshot(session, cfg, tenant_id, day)
    before = snapshot(session, cfg, tenant_id, day - timedelta(days=30))
    first = session.scalar(select(func.min(Invoice.issue_date)).where(
        Invoice.tenant_id == tenant_id))  # fmt: skip
    months12 = [m for m in month_starts(day, 12) if first is None or month_end(m, day) >= first]
    months6 = months12[-6:]
    snaps = {m: snapshot(session, cfg, tenant_id, month_end(m, day)) for m in months6}

    month_start = day.replace(day=1)
    prev_day = same_day_previous_month(day)
    collected_now = _collected(session, tenant_id, month_start, day)
    collected_before = _collected(session, tenant_id, prev_day.replace(day=1), prev_day)
    collected = [MonthBar(m, month_label(m), _collected(session, tenant_id, m, month_end(m, day)),
                          m == month_start) for m in months12]  # fmt: skip
    sent = [MonthBar(m, month_label(m), sent_dunning(session, tenant_id, m, month_end(m, day)),
                     m == month_start) for m in months12]  # fmt: skip
    recovered = _recovered_by_month(session, tenant_id, months12, day)
    recovered_bars = [MonthBar(m, month_label(m), recovered.get(m, ZERO), m == month_start)
                      for m in months12]  # fmt: skip
    for m in months12:
        if m not in snaps:
            snaps[m] = snapshot(session, cfg, tenant_id, month_end(m, day))
    overdue_trend = [MonthBar(m, month_label(m), snaps[m].overdue, m == month_start)
                     for m in months12]  # fmt: skip
    sent_now = sent_dunning(session, tenant_id, day - timedelta(days=29), day)
    sent_before = sent_dunning(session, tenant_id, day - timedelta(days=59),
                               day - timedelta(days=30))  # fmt: skip
    share_now, dunned_n = recovered_share(session, cfg, tenant_id, day, rows)
    share_before, _ = recovered_share(session, cfg, tenant_id, day - timedelta(days=90))

    kpis = [
        Kpi("open", "Da incassare", now.open_total, before.open_total, "eur", None,
            "30 giorni fa", [snaps[m].open_total for m in months6], "Da incassare, fine mese"),
        Kpi("late_count", "Fatture scadute", now.overdue_invoices, before.overdue_invoices,
            "count", False, "30 giorni fa", [snaps[m].overdue_invoices for m in months6],
            "Fatture scadute, fine mese"),
        Kpi("overdue", "Insoluti", now.overdue, before.overdue, "eur", False, "30 giorni fa",
            [snaps[m].overdue for m in months6], "Scaduto, fine mese"),
        Kpi("sent", "Solleciti inviati", sent_now, sent_before, "count", None,
            "30 giorni prima", [b.value for b in sent[-6:]], "Solleciti per mese",
            note="ultimi 30 giorni"),
        Kpi("collected", "Incassato nel mese", collected_now, collected_before, "eur", True,
            "stessi giorni del mese prima", [b.value for b in collected[-6:]],
            "Incassato per mese"),
        Kpi("recovered", "Fatture recuperate", share_now, share_before, "pct", True,
            "90 giorni prima", [], "",
            note=f"su {dunned_n} sollecitate in 90 giorni" if dunned_n else
            "nessuna fattura sollecitata in 90 giorni"),
    ]  # fmt: skip

    since = day - timedelta(days=364)
    counts: dict[str, StatusCount] = {s: StatusCount(s, 0, ZERO, ZERO) for s in STATUSES}
    for r in rows:
        if r.issue_date >= since or r.is_open:
            sc = counts[r.status]
            sc.count += 1
            sc.residual += r.residual
            sc.total += r.total

    attention = sorted(
        (r for r in rows if r.status in (OVERDUE, DUNNED, DISPUTED)),
        key=lambda r: r.residual * max(r.days_overdue, 1),
        reverse=True,
    )[:8]

    return Dashboard(
        day=day, kpis=kpis, collected=collected, overdue_trend=overdue_trend,
        statuses=list(counts.values()), dunning_sent=sent, recovered_amount=recovered_bars,
        attention=attention, activity=activity(session, cfg, tenant_id, day, rows),
        issued_since=since,
    )  # fmt: skip


# --- attività recenti -------------------------------------------------------------------------


def activity(session: Session, cfg: TenantConfig, tenant_id: int, day: date,
             rows: list[InvoiceRow], limit: int = 8) -> list[Activity]:  # fmt: skip
    """Ultimi solleciti, incassi abbinati, fatture appena scadute e risposte, per data di lavoro.

    Contano le date del lavoro (giorno del sollecito, data contabile dell'incasso, scadenza),
    non quelle dell'orologio: in una demo su una data passata non compare il futuro."""
    start = day - timedelta(days=14)
    names = customer_names(session, tenant_id)
    out: list[Activity] = []

    for action in session.scalars(
        select(DunningAction).where(
            DunningAction.tenant_id == tenant_id, DunningAction.status == ActionStatus.DONE,
            DunningAction.kind.in_([ActionKind.MESSAGE, ActionKind.NOTICE]),
            DunningAction.planned_on.between(start, day))
        .order_by(DunningAction.planned_on.desc(), DunningAction.id.desc()).limit(limit)
    ):  # fmt: skip
        what = level_name(action.level) if action.kind == ActionKind.MESSAGE else "Avviso"
        out.append(Activity(action.planned_on, "sollecito", f"{what} inviato",
                            names.get(action.customer_id, "?"), action.total,
                            f"/clienti/{action.customer_id}"))  # fmt: skip

    paid = session.execute(
        select(BankTransaction.booking_date, BankTransaction.id, Invoice.customer_id,
               Invoice.number, Invoice.id, func.sum(Allocation.amount))
        .join(Allocation, (Allocation.tenant_id == BankTransaction.tenant_id)
              & (Allocation.bank_transaction_id == BankTransaction.id))
        .join(Installment, (Installment.tenant_id == Allocation.tenant_id)
              & (Installment.id == Allocation.installment_id))
        .join(Invoice, (Invoice.tenant_id == Installment.tenant_id)
              & (Invoice.id == Installment.invoice_id))
        .where(BankTransaction.tenant_id == tenant_id,
               Allocation.status == AllocationStatus.CONFIRMED,
               BankTransaction.booking_date.between(start, day))
        .group_by(BankTransaction.booking_date, BankTransaction.id, Invoice.customer_id,
                  Invoice.number, Invoice.id)
        .order_by(BankTransaction.booking_date.desc(), BankTransaction.id.desc()).limit(limit)
    ).all()  # fmt: skip
    for booked, _, customer_id, number, invoice_id, amount in paid:
        out.append(Activity(booked, "incasso", f"Incasso abbinato alla fattura {number}",
                            names.get(customer_id, "?"), amount,
                            f"/fatture/{invoice_id}"))  # fmt: skip

    for r in rows:
        if r.is_open and r.due_date and start <= r.due_date < day and r.days_overdue > 0:
            out.append(
                Activity(
                    r.due_date,
                    "scadenza",
                    f"Fattura {r.number} scaduta",
                    r.customer_name,
                    r.residual,
                    f"/fatture/{r.invoice_id}",
                )
            )

    for msg in session.scalars(
        select(Message).where(
            Message.tenant_id == tenant_id, Message.direction == MessageDirection.INBOUND,
            Message.received_at.is_not(None))
        .order_by(Message.received_at.desc()).limit(limit)
    ):  # fmt: skip
        received = msg.received_at.date()
        if start <= received <= day:
            who = names.get(msg.customer_id, "mittente sconosciuto")
            out.append(
                Activity(
                    received,
                    "risposta",
                    "Risposta di un cliente",
                    who,
                    None,
                    f"/clienti/{msg.customer_id}" if msg.customer_id else None,
                )
            )

    # Al massimo tre per tipo: si vede un po' di tutto, non otto incassi dello stesso giorno.
    order = {"risposta": 0, "incasso": 1, "sollecito": 2, "scadenza": 3}
    out.sort(key=lambda a: (a.on, -order[a.kind]), reverse=True)
    picked, per_kind = [], defaultdict(int)
    for a in out:
        if per_kind[a.kind] < 3:
            picked.append(a)
            per_kind[a.kind] += 1
    return picked[:limit]
