"""Utilità comuni del generatore: importi in Decimal e calendario lavorativo italiano."""

import calendar
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import cache

import holidays

CENT = Decimal("0.01")


def q2(value: Decimal | int | str) -> Decimal:
    """Arrotonda al centesimo (mezzo per eccesso, come nei gestionali)."""
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def cents(rng_value: int) -> Decimal:
    """Da centesimi interi a Decimal in euro."""
    return (Decimal(rng_value) / 100).quantize(CENT)


def split_amount(total: Decimal, parts: int) -> list[Decimal]:
    """Divide in parti uguali; l'eventuale resto in centesimi va sull'ultima parte."""
    base = q2(total / parts)
    return [base] * (parts - 1) + [total - base * (parts - 1)]


def end_of_month(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


@cache
def _italian_holidays(year: int) -> frozenset[date]:
    return frozenset(holidays.country_holidays("IT", years=year).keys())


def is_business_day(d: date) -> bool:
    return d.weekday() < 5 and d not in _italian_holidays(d.year)


def next_business_day(d: date) -> date:
    """Il giorno stesso se lavorativo, altrimenti il primo lavorativo successivo."""
    while not is_business_day(d):
        d += timedelta(days=1)
    return d


def add_business_days(d: date, n: int) -> date:
    d = next_business_day(d)
    for _ in range(n):
        d = next_business_day(d + timedelta(days=1))
    return d


def business_days_in_month(year: int, month: int) -> list[date]:
    last = calendar.monthrange(year, month)[1]
    return [
        date(year, month, day)
        for day in range(1, last + 1)
        if is_business_day(date(year, month, day))
    ]


def it_date(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def it_amount(value: Decimal) -> str:
    """1234.5 -> '1.234,50' (formato dell'home banking italiano)."""
    return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


MONTH_NAMES = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
               "agosto", "settembre", "ottobre", "novembre", "dicembre"]  # fmt: skip
