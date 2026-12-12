"""Finestra oraria d'invio (messaging.send_window): niente solleciti alle 23 dopo un giro
recuperato (VM spenta alle 8, giornata partita all'accensione). Vale anche per il pulsante."""

from datetime import datetime, time

import pytest

from app import clock
from app.config import ConfigError, load_tenant_config
from app.config.loader import _parse
from app.sending.dispatcher import window_problem
from tests.messaging.test_sending import FIRST_DAY


def at(hh: int, mm: int = 0) -> datetime:
    return datetime.combine(FIRST_DAY, time(hh, mm), clock.ROME)


def test_finestra_dalla_configurazione_con_un_valore_predefinito():
    lorvani = load_tenant_config("lorvani")
    assert lorvani.messaging.send_window == (time(8), time(18))


@pytest.mark.parametrize("value", ["8-18", "08:00", "18:00-08:00", "08:00-08:00", "25:00-26:00",
                                   "08:00 18:00", 8])  # fmt: skip
def test_finestra_non_valida(value, tmp_path):
    import yaml

    data = yaml.safe_load(open("config/tenants/lorvani.yaml", encoding="utf-8"))
    data["messaging"]["send_window"] = value
    with pytest.raises(ConfigError, match="messaging.send_window"):
        _parse("lorvani", data)


def test_senza_la_voce_vale_08_18():
    import yaml

    data = yaml.safe_load(open("config/tenants/lorvani.yaml", encoding="utf-8"))
    data["messaging"].pop("send_window", None)
    assert _parse("lorvani", data).messaging.send_window == (time(8), time(18))


@pytest.mark.parametrize(
    ("now", "problem"),
    [
        (at(7, 59), "fuori dalla finestra d'invio (08:00-18:00)"),
        (at(8), None),
        (at(17, 59), None),
        (at(18), "fuori dalla finestra d'invio (08:00-18:00)"),
        (at(23, 30), "fuori dalla finestra d'invio (08:00-18:00)"),
    ],
)
def test_problema_della_finestra(now, problem, monkeypatch):
    monkeypatch.delenv("SOLLECITO_OGGI", raising=False)
    assert window_problem(load_tenant_config("lorvani"), now) == problem


def test_con_una_data_simulata_l_ora_della_macchina_non_conta(monkeypatch):
    """Demo e video lavorano su una data finta a qualunque ora: la finestra non si applica."""
    monkeypatch.setenv("SOLLECITO_OGGI", "2026-09-07")
    assert window_problem(load_tenant_config("lorvani"), at(23)) is None
