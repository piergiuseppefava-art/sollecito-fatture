"""Termini di pagamento del generatore.

Implementazione indipendente da quella dello scadenzario (Fase 4), così i due calcoli si
controllano a vicenda. Codici: `30DF` (giorni data fattura), `60FM` (data fattura + 60
giorni, poi fine di quel mese), `60-120FM` (rate di pari importo a 60 e 120 giorni FM).
La scadenza è quella nominale, come la scrive il gestionale nell'XML (senza spostarla al
primo giorno lavorativo).

Regole dell'azienda (`Rule`, dalla sezione `scheduling` del suo file): fine mese a mesi
commerciali (`60FM` = fine del secondo mese dopo quello della fattura) e mesi esclusi (una
scadenza in agosto slitta al giorno N del primo mese non escluso).
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from synthetic.util import add_months, end_of_month, split_amount

_TERMS_RE = re.compile(r"^(\d+(?:-\d+)*)(DF|FM)$")


@dataclass(frozen=True)
class Terms:
    code: str
    days: tuple[int, ...]
    end_of_month: bool

    @property
    def installments(self) -> int:
        return len(self.days)


def parse_terms(code: str) -> Terms:
    m = _TERMS_RE.match(code)
    if not m:
        raise ValueError(f"codice termini non valido: {code!r}")
    days = tuple(int(x) for x in m.group(1).split("-"))
    if list(days) != sorted(set(days)):
        raise ValueError(f"giorni non crescenti nel codice termini: {code!r}")
    return Terms(code, days, m.group(2) == "FM")


@dataclass(frozen=True)
class Rule:
    """Termini di un cliente con le regole dell'azienda che li accompagnano."""

    terms: Terms
    commercial_months: bool = False  # fine mese contato in mesi, non in giorni
    excluded_months: frozenset[int] = frozenset()
    shift_day: int = 10


def make_rule(tenant: dict, code: str, erp_code: str | None = None) -> Rule:
    """Regola per un codice termini; i mesi esclusi del codice del gestionale prevalgono."""
    sched = tenant.get("scheduling") or {}
    entry = (tenant.get("payment_terms") or {}).get(erp_code or "") or {}
    months = entry.get("excluded_months")
    if months is None:
        months = sched.get("excluded_months") or []
    return Rule(
        parse_terms(code),
        commercial_months=sched.get("end_of_month") == "add_months_then_eom",
        excluded_months=frozenset(int(m) for m in months),
        shift_day=int(sched.get("excluded_shift_day", 10)),
    )


def due_dates(rule: Rule | Terms, issue_date: date) -> list[date]:
    if isinstance(rule, Terms):
        rule = Rule(rule)
    terms = rule.terms
    out = []
    for n in terms.days:
        if not terms.end_of_month:
            d = issue_date + timedelta(days=n)
        elif rule.commercial_months:
            d = end_of_month(add_months(issue_date.replace(day=1), n // 30))
        else:
            d = end_of_month(issue_date + timedelta(days=n))
        while d.month in rule.excluded_months:
            nxt = add_months(d.replace(day=1), 1)
            d = nxt.replace(day=min(rule.shift_day, end_of_month(nxt).day))
        out.append(d)
    return out


def schedule(rule: Rule | Terms, issue_date: date, total: Decimal) -> list[tuple[date, Decimal]]:
    """Scadenze e importi delle rate (rate di pari importo, resto sull'ultima)."""
    dates = due_dates(rule, issue_date)
    return list(zip(dates, split_amount(total, len(dates)), strict=True))
