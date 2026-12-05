"""Formati all'italiana per le pagine: importi, numeri, date. Filtri di Jinja.

Gli importi restano Decimal fino alla stringa: niente float.
"""

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

MONTHS = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
          "settembre", "ottobre", "novembre", "dicembre"]  # fmt: skip
MONTHS_SHORT = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov",
                "dic"]  # fmt: skip
WEEKDAYS = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]


def num(value: Decimal | int | None, decimals: int = 0) -> str:
    """743.389 · 80,7."""
    if value is None:
        return "–"
    q = Decimal(1).scaleb(-decimals)
    text = f"{Decimal(value).quantize(q, ROUND_HALF_UP):,.{decimals}f}"
    return text.replace(",", "X").replace(".", ",").replace("X", ".")


def eur(value: Decimal | int | None) -> str:
    """12.450,00 €."""
    return "–" if value is None else f"{num(value, 2)} €"


def eur_short(value: Decimal | int | None) -> str:
    """820 € · 8.450 € · 743 mila € · 3,32 mln €."""
    if value is None:
        return "–"
    v = Decimal(value)
    if abs(v) >= 1_000_000:
        return f"{num(v / 1_000_000, 2)} mln €"
    if abs(v) >= 10_000:
        return f"{num(v / 1000)} mila €"
    return f"{num(v)} €"


def ddmmyyyy(value: date | datetime | None) -> str:
    return "–" if value is None else value.strftime("%d/%m/%Y")


def long_date(value: date) -> str:
    """lunedì 7 settembre 2026."""
    return f"{WEEKDAYS[value.weekday()]} {value.day} {MONTHS[value.month - 1]} {value.year}"


def plural(n: int, one: str, many: str) -> str:
    return f"{num(n)} {one if n == 1 else many}"


FILTERS = {
    "num": num,
    "eur": eur,
    "eur_short": eur_short,
    "data": ddmmyyyy,
    "data_lunga": long_date,
}
