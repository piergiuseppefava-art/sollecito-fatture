"""Scadenzario: le rate aperte per data di scadenza, per il calendario e per la lista.

Una rata è «scaduta» se la scadenza effettiva (spostata al primo giorno lavorativo) è passata,
«imminente» se cade entro `scheduling.due_soon_days` giorni, «futura» dopo. Le rate senza
scadenza restano a parte: non vanno nel calendario. Note di credito escluse.
"""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models.enums import CREDIT_NOTE_TYPES
from app.receivables.aging import NOT_DUE, UNDATED, InstallmentLine, installment_lines
from app.reporting.invoices import customer_names

OVERDUE, SOON, LATER, UNDATED_KIND = "scaduta", "imminente", "futura", "senza_scadenza"
KIND_ORDER = {OVERDUE: 0, SOON: 1, LATER: 2, UNDATED_KIND: 3}
ZERO = Decimal("0.00")


@dataclass(frozen=True)
class DueRow:
    line: InstallmentLine
    customer_name: str
    kind: str
    days: int | None  # giorni alla scadenza effettiva; negativi = di ritardo

    @property
    def due(self) -> date | None:
        return self.line.effective_due_date

    @property
    def moved(self) -> bool:
        """Scadenza spostata da un festivo o da un fine settimana."""
        return self.line.due_date != self.line.effective_due_date


def kind_for(days: int | None, soon_days: int) -> str:
    if days is None:
        return UNDATED_KIND
    if days < 0:
        return OVERDUE
    return SOON if days <= soon_days else LATER


def due_rows(session: Session, cfg: TenantConfig, tenant_id: int, day: date) -> list[DueRow]:
    names = customer_names(session, tenant_id)
    soon = cfg.scheduling.due_soon_days
    rows = []
    for line in installment_lines(session, cfg, tenant_id, day, open_only=True):
        if line.document_type in CREDIT_NOTE_TYPES:
            continue
        due = line.effective_due_date
        days = (due - day).days if due else None
        rows.append(DueRow(line, names.get(line.customer_id, "?"), kind_for(days, soon), days))
    rows.sort(key=lambda r: (r.due or date.max, r.customer_name.casefold(), r.line.number))
    return rows


def bucket_name(label: str) -> str:
    """Fascia di ritardo per il CSV: «non scaduto», «1-30 giorni», «oltre 90 giorni»."""
    if label == NOT_DUE:
        return "non scaduto"
    if label == UNDATED:
        return "senza scadenza"
    return label.replace("oltre_", "oltre ") + " giorni"


@dataclass
class Cell:
    day: date
    in_month: bool
    total: Decimal = ZERO
    count: int = 0
    kind: str | None = None  # il più urgente del giorno
    is_today: bool = False


def month_grid(rows: list[DueRow], year: int, month: int, today: date) -> list[list[Cell]]:
    """Settimane da lunedì a domenica che coprono il mese, con i totali per giorno."""
    first = date(year, month, 1)
    start = first - timedelta(days=first.weekday())
    last = date(year, month, calendar.monthrange(year, month)[1])
    end = last + timedelta(days=6 - last.weekday())
    cells = {}
    d = start
    while d <= end:
        cells[d] = Cell(d, d.month == month, is_today=d == today)
        d += timedelta(days=1)
    for r in rows:
        cell = cells.get(r.due)
        if cell is None:
            continue
        cell.total += r.line.residual
        cell.count += 1
        if cell.kind is None or KIND_ORDER[r.kind] < KIND_ORDER[cell.kind]:
            cell.kind = r.kind
    ordered = list(cells.values())
    return [ordered[i : i + 7] for i in range(0, len(ordered), 7)]
