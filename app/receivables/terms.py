"""Termini di pagamento: dal codice alle scadenze e agli importi delle rate.

Sintassi del codice: `<giorni>[-<giorni>...]<DF|FM>[+<giorno fisso>]`
- `30DF`: 30 giorni data fattura; `0DF`: rimessa diretta;
- `60FM`: 60 giorni fine mese; `60-120FM`: due rate di pari importo a 60 e 120 giorni FM;
- `60FM+10`: la scadenza si sposta al primo giorno 10 uguale o successivo (il 10 del mese
  dopo il fine mese).

Fine mese, due convenzioni (da verificare con ogni azienda):
- `add_days_then_eom` (predefinita): data fattura + N giorni, poi fine di quel mese;
- `add_months_then_eom`: N/30 mesi commerciali dopo il mese della fattura, poi fine mese.
  Esempio 31/12 a 60FM: 31/03 con la prima, 28/02 con la seconda.

Mesi esclusi (es. "agosto escluso"): una scadenza che cade in un mese escluso slitta al
giorno indicato del primo mese successivo non escluso.

La scadenza calcolata è quella contrattuale (nominale). Lo spostamento al primo giorno
lavorativo vale solo per il sollecito (vedi calendar.py).
"""

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

TERMS_RE = re.compile(r"^(\d{1,3}(?:-\d{1,3})*)(DF|FM)(?:\+(\d{1,2}))?$")
CENT = Decimal("0.01")


class EndOfMonth(StrEnum):
    ADD_DAYS_THEN_EOM = "add_days_then_eom"
    ADD_MONTHS_THEN_EOM = "add_months_then_eom"


@dataclass(frozen=True)
class Terms:
    code: str
    days: tuple[int, ...]
    end_of_month: bool
    fixed_day: int | None = None

    @property
    def installments(self) -> int:
        return len(self.days)


@dataclass(frozen=True)
class TermsRule:
    """Termini più le regole dell'azienda o del cliente che li accompagnano."""

    terms: Terms
    eom: EndOfMonth = EndOfMonth.ADD_DAYS_THEN_EOM
    excluded_months: frozenset[int] = field(default_factory=frozenset)
    excluded_shift_day: int = 10


def parse_terms(code: str) -> Terms:
    m = TERMS_RE.match(code or "")
    if not m:
        raise ValueError(f"codice termini non valido: {code!r}")
    days = tuple(int(x) for x in m.group(1).split("-"))
    if list(days) != sorted(set(days)):
        raise ValueError(f"giorni non crescenti nel codice termini: {code!r}")
    fixed = int(m.group(3)) if m.group(3) else None
    if fixed is not None and not 1 <= fixed <= 31:
        raise ValueError(f"giorno fisso fuori intervallo nel codice termini: {code!r}")
    return Terms(code, days, m.group(2) == "FM", fixed)


def make_rule(
    code: str,
    eom: str | EndOfMonth = EndOfMonth.ADD_DAYS_THEN_EOM,
    excluded_months: tuple[int, ...] | frozenset[int] = (),
    excluded_shift_day: int = 10,
) -> TermsRule:
    terms = parse_terms(code)
    eom = EndOfMonth(eom)
    if eom == EndOfMonth.ADD_MONTHS_THEN_EOM and terms.end_of_month:
        if any(d % 30 for d in terms.days):
            raise ValueError(
                f"{code}: con i mesi commerciali i giorni devono essere multipli di 30"
            )
    months = frozenset(excluded_months)
    if not months <= set(range(1, 13)) or len(months) == 12:
        raise ValueError(f"mesi esclusi non validi: {sorted(months)}")
    if not 1 <= excluded_shift_day <= 31:
        raise ValueError(f"giorno di slittamento non valido: {excluded_shift_day}")
    return TermsRule(terms, eom, months, excluded_shift_day)


def _last_day(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def _end_of_month(d: date) -> date:
    return d.replace(day=_last_day(d.year, d.month))


def _add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, _last_day(year, month)))


def _day_in_month(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, _last_day(year, month)))


def _next_fixed_day(d: date, day: int) -> date:
    candidate = _day_in_month(d.year, d.month, day)
    if candidate >= d:
        return candidate
    following = _add_months(d.replace(day=1), 1)
    return _day_in_month(following.year, following.month, day)


def due_dates(rule: TermsRule, issue_date: date) -> list[date]:
    terms = rule.terms
    out = []
    for n in terms.days:
        if not terms.end_of_month:
            d = issue_date + timedelta(days=n)
        elif rule.eom == EndOfMonth.ADD_DAYS_THEN_EOM:
            d = _end_of_month(issue_date + timedelta(days=n))
        else:
            d = _end_of_month(_add_months(issue_date.replace(day=1), n // 30))
        if terms.fixed_day:
            d = _next_fixed_day(d, terms.fixed_day)
        while d.month in rule.excluded_months:
            following = _add_months(d.replace(day=1), 1)
            d = _day_in_month(following.year, following.month, rule.excluded_shift_day)
        out.append(d)
    return out


def split_amount(total: Decimal, parts: int) -> list[Decimal]:
    """Rate di pari importo; i centesimi di resto vanno sull'ultima."""
    base = (total / parts).quantize(CENT, rounding=ROUND_HALF_UP)
    return [base] * (parts - 1) + [total - base * (parts - 1)]


def schedule(rule: TermsRule, issue_date: date, total: Decimal) -> list[tuple[date, Decimal]]:
    dates = due_dates(rule, issue_date)
    return list(zip(dates, split_amount(total, len(dates)), strict=True))
