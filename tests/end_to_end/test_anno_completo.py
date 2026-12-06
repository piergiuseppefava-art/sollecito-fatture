"""Simulazione dell'intero sistema su 12 mesi di dati sintetici (Fase 12).

Genera il dataset completo di Lorvani (seed 42, lo stesso di data/synthetic/seed-42), lo importa
e lo riconcilia nel database di test, poi fa girare il motore giorno per giorno sull'anno.
Le due regole che non si negoziano: nessun abbinamento automatico sbagliato e nessun sollecito
a chi aveva già pagato.

È lento (qualche minuto): non gira con `uv run pytest`, si lancia a parte prima di una demo
o dopo una modifica a riconciliazione e motore:

    uv run pytest -m lento
"""

import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text

from app.config import load_tenant_config, sync_tenant
from app.importers import cli as import_cli
from synthetic import generate as gen
from synthetic.evaluate_dunning import evaluate as evaluate_dunning
from synthetic.evaluate_reconciliation import evaluate as evaluate_reconciliation
from synthetic.params import Params

pytestmark = pytest.mark.lento

SEED = 42


@pytest.fixture(scope="module")
def full_dataset(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("anno") / f"seed-{SEED}"
    manifest = gen.generate(SEED, Params.for_tenant("lorvani", gen.load_tenant("lorvani")), out)
    assert manifest["params"]["months"] == 12
    return out


def test_un_anno_senza_errori_automatici(session, full_dataset):
    cfg = load_tenant_config("lorvani")
    tenant = sync_tenant(session, cfg)
    import_cli.import_dataset(session, cfg, tenant, full_dataset)  # comprende la riconciliazione
    session.execute(text("ANALYZE"))

    rec = evaluate_reconciliation(session, cfg, tenant, full_dataset)
    assert rec.auto_wrong == 0, rec.errors[:5]
    assert rec.iban_errors == []
    assert rec.pct("auto_corretto", "auto_equivalente") >= 90

    manifest = json.loads((full_dataset / "manifest.json").read_text())
    start = date.fromisoformat(manifest["params"]["start"])
    end = date.fromisoformat(manifest["reference_date"])
    ev = evaluate_dunning(session, cfg, tenant, full_dataset, start, end)
    assert ev.unjustified == [], ev.unjustified[:5]  # nessun sollecito a chi aveva pagato
    assert ev.calendar_errors == [], ev.calendar_errors[:5]
    assert ev.sequence_errors == [], ev.sequence_errors[:5]
    assert ev.punctual_without_cases == []
    assert sum(v for k, v in ev.actions.items() if k != "preavviso") > 0
