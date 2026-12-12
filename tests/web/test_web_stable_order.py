"""Righe a pari merito nell'ordinamento: l'id è l'ultima chiave, nello stesso verso.

Prima restavano nell'ordine in cui arrivavano dal database: l'ordine di una pagina non era
definito, e non si poteva confrontarlo riga per riga con un'altra implementazione
(blocco 2 della terza revisione: equivalenza tra filtri in Python e in SQL).
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from app.receivables.aging import InstallmentLine
from app.reporting.customers import CustomerRow
from app.reporting.invoices import OPEN, InvoiceRow
from app.reporting.schedule import OVERDUE, DueRow
from web.views import customers, invoices, schedule

D, ZERO = date(2026, 9, 1), Decimal("0.00")


def invoice(i: int) -> InvoiceRow:
    return InvoiceRow(i, 1, "Rossi", f"{i}/2026", D, D, Decimal("10.00"), ZERO,
                      Decimal("10.00"), 0, OPEN, None, None, "")  # fmt: skip


def customer(i: int) -> CustomerRow:
    return CustomerRow(i, "Rossi", None, "", None, None, 1, Decimal("10.00"), ZERO, 0, None,
                       "Regolare", "")  # fmt: skip


def due(i: int) -> DueRow:
    line = InstallmentLine(i, 1, 1, "TD01", "1/2026", D, i, D, D, None, None, Decimal("10.00"),
                           ZERO, Decimal("10.00"), ZERO, 0, "non_scaduto")  # fmt: skip
    return DueRow(line, "Rossi", OVERDUE, 0)


@pytest.mark.parametrize("desc", [False, True])
@pytest.mark.parametrize("sort", sorted(invoices.SORT_KEYS))
def test_fatture(sort, desc):
    rows = [invoice(i) for i in (3, 1, 2)]
    for r in rows:
        r.number = "1/2026"  # tutto a pari merito, anche il numero
    got = [r.invoice_id for r in invoices.ordered(rows, replace(invoices.Filters(), sort=sort,
                                                                  desc=desc))]  # fmt: skip
    assert got == ([3, 2, 1] if desc else [1, 2, 3])


@pytest.mark.parametrize("desc", [False, True])
@pytest.mark.parametrize("sort", sorted(customers.SORT_KEYS))
def test_clienti(sort, desc):
    rows = [customer(i) for i in (3, 1, 2)]
    got = [r.id for r in customers.ordered(rows, replace(customers.Filters(), sort=sort,
                                                            desc=desc))]  # fmt: skip
    assert got == ([3, 2, 1] if desc else [1, 2, 3])


@pytest.mark.parametrize("desc", [False, True])
@pytest.mark.parametrize("sort", sorted(schedule.SORT_KEYS))
def test_scadenzario(sort, desc):
    rows = [due(i) for i in (3, 1, 2)]
    f = replace(schedule.Filters(), sort=sort, desc=desc)
    got = [r.line.installment_id for r in schedule.ordered(rows, f)]
    assert got == ([3, 2, 1] if desc else [1, 2, 3])


def test_chiave_del_numero_calcolata_una_volta_per_numero():
    """Con 22.480 fatture la chiave (un'espressione regolare per riga) costava ~65 ms a ogni
    pagina: si memorizza per numero, in memoria, con un limite."""
    invoices.number_key.cache_clear()
    rows = [invoice(i) for i in range(1, 51)]
    f = invoices.Filters()
    invoices.ordered(rows, f)
    invoices.ordered(rows, f)
    info = invoices.number_key.cache_info()
    assert (info.misses, info.hits) == (50, 50)
    assert info.maxsize and info.maxsize >= 100_000
    assert invoices.number_key("91/2026") < invoices.number_key("126/2026")
    assert invoices.number_key("2005/2025") < invoices.number_key("91/2026")
