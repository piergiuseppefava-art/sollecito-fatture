"""Stima della chiusura della demo (Fase 12) e risposte pronte del Simulatore."""

from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest
import yaml

from app.reporting.estimate import (
    CONFIG,
    EstimateConfigError,
    estimate,
    load_assumptions,
    measured,
)
from dashboard.views.simulatore import EXAMPLES, example_text, long_date, promise_day


def write(tmp_path: Path, mutate) -> Path:
    raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    mutate(raw)
    path = tmp_path / "stima.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def test_le_ipotesi_del_progetto_si_caricano_con_la_fonte():
    a = load_assumptions()
    assert a["ore_settimanali"].values == (D(4), D(7))
    assert a["costo_denaro"].values == (D("0.045"),)
    assert all(x.source for x in a.values())


@pytest.mark.parametrize(
    "mutate, match",
    [
        (lambda r: r.update(ore_settimanli=r.pop("ore_settimanali")), "sconosciute"),
        (lambda r: r["costo_denaro"].pop("fonte"), "fonte"),
        (lambda r: r["giorni_recuperati"].update(valori=[3]), "prudente, ottimista"),
        (lambda r: r["costo_denaro"].update(valore="tanto"), "non è un numero"),
        (lambda r: r["quota_risparmiata"].update(valori=[-0.5, 0.7]), "negativo"),
    ],
)
def test_ipotesi_sbagliate_rifiutate(tmp_path, mutate, match):
    with pytest.raises(EstimateConfigError, match=match):
        load_assumptions(write(tmp_path, mutate))


def test_calcolo_prudente_e_ottimista():
    prudent, optimistic = estimate(load_assumptions(), D("3650000"), D("10"))
    # 4 h × 46 settimane = 184 h, metà risparmiate; 10.000 €/giorno × 3 giorni = 30.000 €.
    assert (prudent.hours_year, prudent.hours_saved) == (D(184), D(92))
    assert (prudent.days_recovered, prudent.cash_freed) == (D("3.0"), D(30000))
    assert prudent.interest_saved == D(1400)  # 30.000 × 4,5% = 1.350, alle centinaia
    assert (optimistic.hours_saved, optimistic.cash_freed) == (D(225), D(50000))


def test_non_si_recupera_piu_ritardo_di_quello_che_ce():
    prudent, optimistic = estimate(load_assumptions(), D("3650000"), D("2"))
    assert prudent.days_recovered == optimistic.days_recovered == D("2.0")
    assert estimate(load_assumptions(), D("3650000"), D("-1"))[0].cash_freed == 0


def test_misurato_senza_dati(session, make):
    tenant = make.tenant()
    m = measured(session, tenant.id, date(2026, 9, 7))
    assert (m.payments, m.messages, m.tasks, m.auto_pct) == (0, 0, 0, None)
    assert m.start == date(2026, 6, 10)


def test_risposte_pronte_con_fatture_e_data():
    assert promise_day(date(2026, 9, 7)) == date(2026, 9, 18)  # lunedì → venerdì dopo
    assert promise_day(date(2026, 9, 11)) == date(2026, 9, 18)  # venerdì → il successivo
    assert long_date(date(2026, 9, 18)) == "venerdì 18 settembre"
    promise = example_text(EXAMPLES["Promessa"], ["1318/2026"], date(2026, 9, 7))
    assert "la fattura 1318/2026" in promise and "venerdì 18 settembre" in promise
    dispute = example_text(EXAMPLES["Contestazione"], ["1/2026", "2/2026"], date(2026, 9, 7))
    assert "per le fatture 1/2026 e 2/2026 non paghiamo" in dispute
    assert example_text(EXAMPLES["Già pagato"], [], date(2026, 9, 7)) == EXAMPLES["Già pagato"]
