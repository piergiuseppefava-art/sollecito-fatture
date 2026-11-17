"""Stima del valore del servizio per un'azienda (chiusura della demo, Fase 12).

Due voci, ciascuna in due scenari (prudente e ottimista):
- tempo: ore all'anno su incassi e solleciti × quota che il sistema toglie;
- liquidità: fatturato giornaliero × giorni di ritardo recuperati = cassa liberata una volta,
  che al costo del denaro vale oneri finanziari risparmiati ogni anno.

Le ipotesi stanno in `config/stima.yaml` con la loro fonte. I giorni recuperati non superano
il ritardo attuale dell'azienda: non si può recuperare più ritardo di quello che c'è.
Accanto alla stima, quello che il sistema ha fatto davvero nella finestra (misurato).
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import BankTransaction, DunningAction, ReconciliationResult
from app.models.enums import (
    ActionKind,
    ActionStatus,
    ReconciliationOutcome,
    TransactionCategory,
)
from app.reconciliation.engine import ACTOR as RECONCILER

CONFIG = Path(__file__).resolve().parents[2] / "config" / "stima.yaml"
RANGES = ("ore_settimanali", "quota_risparmiata", "giorni_recuperati", "minuti_telefonata")
SINGLE = ("settimane_lavorative", "costo_denaro", "ritardo_medio_settore")
SCENARIOS = ("prudente", "ottimista")


class EstimateConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Assumption:
    values: tuple[Decimal, ...]  # uno, oppure (prudente, ottimista)
    source: str


def load_assumptions(path: Path = CONFIG) -> dict[str, Assumption]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    unknown = set(raw) - set(RANGES) - set(SINGLE)
    missing = (set(RANGES) | set(SINGLE)) - set(raw)
    if unknown or missing:
        raise EstimateConfigError(
            f"{path.name}: chiavi sconosciute {sorted(unknown)}, mancanti {sorted(missing)}"
        )
    out = {}
    for key, entry in raw.items():
        if not isinstance(entry, dict) or not entry.get("fonte"):
            raise EstimateConfigError(f"{path.name}: {key} deve avere un valore e la fonte")
        if key in RANGES:
            vals = entry.get("valori")
            if not isinstance(vals, list) or len(vals) != 2:
                raise EstimateConfigError(f"{path.name}: {key}.valori = [prudente, ottimista]")
        else:
            vals = [entry.get("valore")]
        try:
            values = tuple(Decimal(str(v)) for v in vals)
        except ArithmeticError as exc:
            raise EstimateConfigError(f"{path.name}: {key} non è un numero") from exc
        if any(v < 0 for v in values):
            raise EstimateConfigError(f"{path.name}: {key} negativo")
        out[key] = Assumption(values, str(entry["fonte"]))
    return out


@dataclass(frozen=True)
class Scenario:
    name: str
    hours_year: Decimal  # ore all'anno oggi su incassi e solleciti
    hours_saved: Decimal
    days_recovered: Decimal
    cash_freed: Decimal  # euro, una volta
    interest_saved: Decimal  # euro all'anno


def _q(value: Decimal, places: str = "1") -> Decimal:
    return value.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def _round_to(value: Decimal, step: int) -> Decimal:
    """Arrotonda a migliaia o centinaia: una stima non ha i centesimi."""
    return _q(value / step) * step


def estimate(
    assumptions: dict[str, Assumption], annual_revenue: Decimal, current_delay: Decimal
) -> list[Scenario]:
    """Prudente e ottimista per un'azienda con questo fatturato e questo ritardo medio."""
    weeks = assumptions["settimane_lavorative"].values[0]
    rate = assumptions["costo_denaro"].values[0]
    daily = annual_revenue / Decimal(365)
    out = []
    for i, name in enumerate(SCENARIOS):
        hours_year = assumptions["ore_settimanali"].values[i] * weeks
        saved = hours_year * assumptions["quota_risparmiata"].values[i]
        days = min(assumptions["giorni_recuperati"].values[i], max(current_delay, Decimal(0)))
        cash = daily * days
        out.append(
            Scenario(
                name,
                _q(hours_year),
                _q(saved),
                _q(days, "0.1"),
                _round_to(cash, 1000),
                _round_to(cash * rate, 100),
            )  # fmt: skip
        )
    return out


@dataclass(frozen=True)
class Measured:
    """Quello che il sistema ha fatto davvero negli ultimi giorni (finestra)."""

    start: date
    end: date
    payments: int  # incassi dei clienti (bonifici e RiBa) con un esito
    payments_auto: int  # abbinati dal sistema, senza che una persona decidesse
    messages: int  # preavvisi e solleciti preparati dal motore
    tasks: int  # telefonate e altre attività assegnate a una persona

    @property
    def auto_pct(self) -> Decimal | None:
        if not self.payments:
            return None
        return _q(Decimal(self.payments_auto) * 100 / self.payments, "0.1")


def measured(session: Session, tenant_id: int, as_of: date, days: int = 90) -> Measured:
    start = as_of - timedelta(days=days - 1)
    outcomes = (
        ReconciliationOutcome.MATCHED,
        ReconciliationOutcome.PROPOSED,
        ReconciliationOutcome.QUEUED,
    )
    by_system = ReconciliationResult.decided_by == RECONCILER
    rows = session.execute(
        select(ReconciliationResult.outcome, by_system, func.count())
        .join(BankTransaction, BankTransaction.id == ReconciliationResult.bank_transaction_id)
        .where(
            ReconciliationResult.tenant_id == tenant_id,
            BankTransaction.booking_date.between(start, as_of),
            ReconciliationResult.category.in_(
                [TransactionCategory.CUSTOMER_PAYMENT, TransactionCategory.RIBA_CREDIT]
            ),
            ReconciliationResult.outcome.in_(outcomes),
        )
        .group_by(ReconciliationResult.outcome, by_system)
    ).all()  # fmt: skip
    payments = sum(n for _, _, n in rows)
    matched = ReconciliationOutcome.MATCHED
    auto = sum(n for outcome, system, n in rows if outcome == matched and system)
    kinds = dict(
        session.execute(
            select(DunningAction.kind, func.count())
            .where(
                DunningAction.tenant_id == tenant_id,
                DunningAction.planned_on.between(start, as_of),
                DunningAction.status.not_in([ActionStatus.DISCARDED, ActionStatus.SUPERSEDED]),
            )
            .group_by(DunningAction.kind)
        ).all()
    )
    messages = kinds.get(ActionKind.REMINDER, 0) + kinds.get(ActionKind.MESSAGE, 0)
    return Measured(start, as_of, payments, auto, messages, kinds.get(ActionKind.TASK, 0))
