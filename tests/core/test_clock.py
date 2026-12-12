"""Data e ora di lavoro: sempre in Europe/Rome, mai quelle della macchina (un container gira
di solito in UTC: tra mezzanotte e le 2 sarebbe ancora ieri)."""

import ast
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from app import clock

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("utc", "rome"),
    [
        (datetime(2026, 12, 31, 23, 30, tzinfo=UTC), date(2027, 1, 1)),  # ora solare, +1
        (datetime(2026, 6, 30, 22, 30, tzinfo=UTC), date(2026, 7, 1)),  # ora legale, +2
        (datetime(2026, 6, 30, 21, 30, tzinfo=UTC), date(2026, 6, 30)),
        (datetime(2026, 3, 29, 0, 30, tzinfo=UTC), date(2026, 3, 29)),  # notte del cambio
    ],
)
def test_la_data_di_lavoro_e_quella_di_roma(utc, rome):
    assert clock.today(at=utc) == rome
    assert clock.now(at=utc).date() == rome
    assert clock.now(at=utc).utcoffset() is not None


def test_la_data_della_demo_resta_quella_simulata(monkeypatch):
    monkeypatch.setenv("SOLLECITO_OGGI", "2026-09-07")
    assert clock.working_day() == date(2026, 9, 7)
    monkeypatch.delenv("SOLLECITO_OGGI")
    assert clock.working_day() == clock.today()


def _naive_calls(path: Path, root: Path = ROOT) -> list[str]:
    """date.today(), datetime.today(), datetime.utcnow() e datetime.now() senza fuso."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        owner = node.func.value
        name = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
        call = f"{name}.{node.func.attr}"
        no_zone = not node.args and not any(k.arg == "tz" for k in node.keywords)
        if call in ("date.today", "datetime.today", "datetime.utcnow") or (
            call == "datetime.now" and no_zone
        ):
            found.append(f"{path.relative_to(root)}:{node.lineno} {call}()")
    return found


def test_nessuna_data_della_macchina_fuori_da_clock():
    found = []
    for folder in ("app", "web"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            if path != ROOT / "app" / "clock.py":
                found += _naive_calls(path)
    assert found == [], "usa app.clock (Europe/Rome):\n" + "\n".join(found)


def test_il_controllo_riconosce_le_chiamate_senza_fuso(tmp_path):
    sample = tmp_path / "x.py"
    sample.write_text("import datetime as dt\nfrom datetime import date, datetime, UTC\n"
                      "a = date.today()\nb = datetime.now()\nc = datetime.now(UTC)\n"
                      "d = datetime.now(tz=UTC)\ne = dt.datetime.utcnow()\n"
                      "f = datetime.today()\n")  # fmt: skip
    found = [x.split(" ")[1] for x in _naive_calls(sample, tmp_path)]
    assert found == ["date.today()", "datetime.now()", "datetime.utcnow()", "datetime.today()"]
