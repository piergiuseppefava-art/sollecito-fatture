"""Giorni lavorativi: sabato, domenica e festivi (nazionali, più il patrono se configurato).

Per il sollecito conta la *scadenza utile*: il primo giorno lavorativo uguale o successivo
alla scadenza contrattuale. Una scadenza di sabato pagata il lunedì non è in ritardo.
"""

from datetime import date, timedelta
from functools import cache

import holidays


class BusinessCalendar:
    def __init__(self, country: str = "IT", subdivision: str | None = None) -> None:
        self.country = country
        self.subdivision = subdivision

    @cache  # noqa: B019 (pochi calendari, vivono quanto il processo)
    def holidays(self, year: int) -> frozenset[date]:
        return frozenset(
            holidays.country_holidays(self.country, subdiv=self.subdivision, years=year).keys()
        )

    def is_business_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays(d.year)

    def next_business_day(self, d: date) -> date:
        """Il giorno stesso se lavorativo, altrimenti il primo lavorativo successivo."""
        while not self.is_business_day(d):
            d += timedelta(days=1)
        return d

    def effective_due_date(self, due: date) -> date:
        return self.next_business_day(due)


@cache
def get_calendar(country: str = "IT", subdivision: str | None = None) -> BusinessCalendar:
    return BusinessCalendar(country, subdivision)
