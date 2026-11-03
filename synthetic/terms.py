"""Termini di pagamento del generatore.

Implementazione indipendente da quella dello scadenzario (Fase 4), così i due calcoli si
controllano a vicenda. Codici: `30DF` (giorni data fattura), `60FM` (data fattura + 60
giorni, poi fine di quel mese), `60-120FM` (rate di pari importo a 60 e 120 giorni FM).
La scadenza è quella nominale, come la scrive il gestionale nell'XML (senza spostarla al
primo giorno lavorativo).
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from synthetic.util import end_of_month, split_amount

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


def due_dates(terms: Terms, issue_date: date) -> list[date]:
    out = []
    for n in terms.days:
        d = issue_date + timedelta(days=n)
        out.append(end_of_month(d) if terms.end_of_month else d)
    return out


def schedule(terms: Terms, issue_date: date, total: Decimal) -> list[tuple[date, Decimal]]:
    """Scadenze e importi delle rate (rate di pari importo, resto sull'ultima)."""
    dates = due_dates(terms, issue_date)
    return list(zip(dates, split_amount(total, terms.installments), strict=True))
