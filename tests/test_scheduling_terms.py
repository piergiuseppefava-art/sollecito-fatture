"""Termini, calendario e fasce (funzioni pure): criterio "Finita quando" della Fase 4."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.receivables.aging import bucket_for, bucket_labels
from app.receivables.calendar import BusinessCalendar
from app.receivables.terms import due_dates, make_rule, parse_terms, schedule, split_amount
from synthetic import terms as synthetic_terms

DAYS = "add_days_then_eom"
MONTHS = "add_months_then_eom"


@pytest.mark.parametrize(
    ("code", "issue", "expected"),
    [
        # giorni data fattura
        ("0DF", date(2026, 3, 15), [date(2026, 3, 15)]),
        ("30DF", date(2026, 1, 31), [date(2026, 3, 2)]),  # 31 gennaio a 30 giorni
        ("30DF", date(2028, 1, 31), [date(2028, 3, 1)]),  # anno bisestile
        ("60DF", date(2026, 3, 15), [date(2026, 5, 14)]),
        ("90DF", date(2026, 11, 30), [date(2027, 2, 28)]),
        # fine mese
        ("60FM", date(2026, 3, 15), [date(2026, 5, 31)]),
        ("90FM", date(2026, 3, 15), [date(2026, 6, 30)]),
        ("120FM", date(2026, 3, 15), [date(2026, 7, 31)]),
        ("60FM", date(2026, 12, 31), [date(2027, 3, 31)]),
        # rate multiple
        ("60-90FM", date(2026, 3, 15), [date(2026, 5, 31), date(2026, 6, 30)]),
        ("60-120FM", date(2026, 3, 15), [date(2026, 5, 31), date(2026, 7, 31)]),
        (
            "30-60-90FM",
            date(2026, 1, 10),
            [date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30)],
        ),
        # giorno fisso: il 10 del mese dopo il fine mese; 31 nei mesi corti = ultimo giorno
        ("60FM+10", date(2026, 3, 15), [date(2026, 6, 10)]),
        ("30DF+15", date(2026, 3, 1), [date(2026, 4, 15)]),
        ("30DF+15", date(2026, 3, 20), [date(2026, 5, 15)]),
        ("30DF+31", date(2026, 1, 15), [date(2026, 2, 28)]),
    ],
)
def test_scadenze_dei_codici(code, issue, expected):
    assert due_dates(make_rule(code), issue) == expected


@pytest.mark.parametrize(
    ("code", "issue", "days_eom", "months_eom"),
    [
        ("60FM", date(2026, 12, 31), date(2027, 3, 31), date(2027, 2, 28)),
        ("30FM", date(2026, 1, 31), date(2026, 3, 31), date(2026, 2, 28)),
        ("30FM", date(2026, 1, 1), date(2026, 1, 31), date(2026, 2, 28)),
        ("90FM", date(2026, 3, 15), date(2026, 6, 30), date(2026, 6, 30)),
    ],
)
def test_due_convenzioni_di_fine_mese(code, issue, days_eom, months_eom):
    assert due_dates(make_rule(code, DAYS), issue) == [days_eom]
    assert due_dates(make_rule(code, MONTHS), issue) == [months_eom]


def test_mesi_esclusi():
    # 60FM da metà giugno = 31 agosto: con agosto escluso slitta al 10 settembre.
    assert due_dates(make_rule("60FM", excluded_months=(8,)), date(2026, 6, 15)) == [
        date(2026, 9, 10)
    ]
    assert due_dates(make_rule("60FM", excluded_months=(8, 9)), date(2026, 6, 15)) == [
        date(2026, 10, 10)
    ]
    rule = make_rule("60FM", excluded_months=(12,), excluded_shift_day=15)
    assert due_dates(rule, date(2026, 10, 20)) == [date(2027, 1, 15)]
    # Mesi non esclusi: nessun effetto.
    assert due_dates(make_rule("60FM", excluded_months=(8,)), date(2026, 3, 15)) == [
        date(2026, 5, 31)
    ]


@pytest.mark.parametrize("code", ["", "60", "60XX", "120-60FM", "60-60FM", "60FM+0", "60FM+32"])
def test_codici_non_validi(code):
    with pytest.raises(ValueError):
        parse_terms(code)


def test_regole_non_valide():
    with pytest.raises(ValueError, match="multipli di 30"):
        make_rule("45FM", MONTHS)
    make_rule("45DF", MONTHS)  # i giorni data fattura non usano i mesi
    with pytest.raises(ValueError):
        make_rule("60FM", excluded_months=(13,))
    with pytest.raises(ValueError):
        make_rule("60FM", excluded_months=tuple(range(1, 13)))


def test_importi_delle_rate():
    assert split_amount(Decimal("1000.01"), 3) == [Decimal("333.34")] * 2 + [Decimal("333.33")]
    assert schedule(make_rule("60-120FM"), date(2026, 3, 15), Decimal("1220.00")) == [
        (date(2026, 5, 31), Decimal("610.00")),
        (date(2026, 7, 31), Decimal("610.00")),
    ]
    rows = schedule(make_rule("30-60-90FM"), date(2026, 3, 15), Decimal("100.00"))
    assert sum(a for _, a in rows) == Decimal("100.00")


def test_stesse_scadenze_del_generatore_per_ogni_giorno():
    """Due implementazioni indipendenti (scadenzario e generatore) devono coincidere."""
    codes = [
        "0DF",
        "30DF",
        "60DF",
        "90DF",
        "30FM",
        "60FM",
        "90FM",
        "120FM",
        "60-90FM",
        "60-120FM",
        "30-60-90FM",
    ]
    day = date(2025, 1, 1)
    while day <= date(2028, 12, 31):
        for code in codes:
            expected = synthetic_terms.due_dates(synthetic_terms.parse_terms(code), day)
            assert due_dates(make_rule(code), day) == expected, (code, day)
        day += timedelta(days=1)


# --- calendario --------------------------------------------------------------------------

CAL = BusinessCalendar()


@pytest.mark.parametrize(
    ("due", "effective"),
    [
        (date(2025, 8, 15), date(2025, 8, 18)),  # Ferragosto venerdì
        (date(2026, 8, 15), date(2026, 8, 17)),  # Ferragosto sabato
        (date(2027, 8, 15), date(2027, 8, 16)),  # Ferragosto domenica
        (date(2026, 12, 25), date(2026, 12, 28)),  # Natale ven, S. Stefano sab
        (date(2027, 1, 1), date(2027, 1, 4)),  # Capodanno venerdì
        (date(2026, 4, 6), date(2026, 4, 7)),  # Lunedì dell'Angelo
        (date(2027, 10, 4), date(2027, 10, 5)),  # San Francesco, festa nazionale dal 2026
        (date(2026, 12, 31), date(2026, 12, 31)),  # giorno lavorativo
        (date(2026, 5, 31), date(2026, 6, 1)),  # domenica
    ],
)
def test_scadenza_utile(due, effective):
    assert CAL.effective_due_date(due) == effective


def test_patrono_solo_se_configurato():
    assert CAL.effective_due_date(date(2026, 8, 26)) == date(2026, 8, 26)
    bergamo = BusinessCalendar(subdivision="BG")  # Sant'Alessandro
    assert bergamo.effective_due_date(date(2026, 8, 26)) == date(2026, 8, 27)


# --- fasce di anzianità -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("days", "label"),
    [
        (None, "senza_scadenza"),
        (-5, "non_scaduto"),
        (0, "non_scaduto"),
        (1, "1-30"),
        (30, "1-30"),
        (31, "31-60"),
        (60, "31-60"),
        (61, "61-90"),
        (90, "61-90"),
        (91, "oltre_90"),
    ],
)
def test_confini_delle_fasce(days, label):
    assert bucket_for(days, (30, 60, 90)) == label


def test_etichette_delle_fasce():
    assert bucket_labels((30, 60, 90)) == ["non_scaduto", "1-30", "31-60", "61-90", "oltre_90"]
    assert bucket_labels((15,)) == ["non_scaduto", "1-15", "oltre_15"]
