"""Data e ora di lavoro, sempre in Europe/Rome.

Mai `date.today()` o `datetime.now()` senza fuso: danno l'ora della macchina, e un container
di solito gira in UTC (tra mezzanotte e le 2 sarebbe ancora il giorno prima). Un test
(`tests/core/test_clock.py`) lo controlla in `app/` e `web/`. Gli istanti salvati nel database
restano in UTC (`datetime.now(UTC)`): conta solo che abbiano il fuso.
"""

import os
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

ROME = ZoneInfo("Europe/Rome")


def now(at: datetime | None = None) -> datetime:
    """L'ora di Roma (`at`: un istante con fuso, per i test)."""
    return (at or datetime.now(UTC)).astimezone(ROME)


def today(at: datetime | None = None) -> date:
    """La data di Roma."""
    return now(at).date()


def working_day() -> date:
    """La data di lavoro: oggi a Roma, o `SOLLECITO_OGGI` (demo su una data simulata)."""
    raw = os.environ.get("SOLLECITO_OGGI")
    return date.fromisoformat(raw) if raw else today()
