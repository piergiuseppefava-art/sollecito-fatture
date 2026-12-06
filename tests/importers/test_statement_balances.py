"""Quadratura e continuità dei saldi degli estratti, con sblocco manuale.

Un estratto con i saldi (camt.053, CBI) deve quadrare (saldo iniziale + movimenti = saldo
finale) e continuare il precedente dello stesso conto (saldo iniziale = saldo finale
precedente). Se no, i movimenti si importano ma il conto resta bloccato: niente solleciti né
invii finché una persona non sblocca con un motivo («nessun movimento nel giorno mancante»
o «reimportato») e una nota, registrati nel registro eventi.
"""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.config import load_tenant_config, sync_tenant
from app.dunning.engine import run_day
from app.importers.cli import import_bank
from app.models import BankTransaction, Event, ImportIssue
from app.reconciliation.bank_data import bank_data_problem
from app.reconciliation.engine import reconcile

FIXTURES = Path(__file__).parents[1] / "fixtures" / "estratti"
DAY = date(2026, 5, 13)  # mercoledì: serve l'estratto fino al 12/5


@pytest.fixture
def cfg():
    base = load_tenant_config("lorvani")
    accounts = tuple(replace(a, statement_required=a.key == "orobica") for a in base.bank_accounts)
    return replace(base, bank_accounts=accounts)


@pytest.fixture
def tenant(session, cfg):
    return sync_tenant(session, cfg)


def load(session, cfg, tenant, tmp_path, name):
    path = tmp_path / name
    path.write_bytes((FIXTURES / name).read_bytes())
    result = import_bank(session, cfg, tenant, path)
    reconcile(session, cfg, tenant)  # movimenti elaborati: qui si provano solo i saldi
    return result


def issues(session, code):
    return session.scalar(select(func.count(ImportIssue.id)).where(ImportIssue.code == code))


def blocks(session):
    return session.scalars(
        select(Event).where(Event.event_type == "bank_statement_broken").order_by(Event.id)
    ).all()


def test_quadratura_che_non_torna_blocca(session, cfg, tenant, tmp_path):
    result = load(session, cfg, tenant, tmp_path, "camt053_non_quadra.xml")
    assert result.status == "importato"
    assert session.scalar(select(func.count(BankTransaction.id))) == 3  # importati comunque
    assert issues(session, "saldi_non_quadrano") == 1
    problem = bank_data_problem(session, cfg, tenant, date(2026, 5, 11))
    assert problem and "non quadra" in problem
    assert run_day(session, cfg, tenant, date(2026, 5, 11)).blocked


def test_estratti_continui_non_bloccano(session, cfg, tenant, tmp_path):
    for name in ("camt053_orobica_20260508.xml", "camt053_orobica_20260511.xml",
                 "camt053_orobica_20260512.xml"):  # fmt: skip
        load(session, cfg, tenant, tmp_path, name)
    assert blocks(session) == []
    assert bank_data_problem(session, cfg, tenant, DAY) is None


def test_primo_estratto_senza_precedente_non_si_controlla(session, cfg, tenant, tmp_path):
    load(session, cfg, tenant, tmp_path, "camt053_orobica_20260512.xml")
    assert blocks(session) == []


def test_giorno_mancante_blocca(session, cfg, tenant, tmp_path):
    """L'8/5 e poi il 12/5, senza l'11/5: il saldo iniziale del 12/5 non è il finale dell'8/5."""
    load(session, cfg, tenant, tmp_path, "camt053_orobica_20260508.xml")
    load(session, cfg, tenant, tmp_path, "camt053_orobica_20260512.xml")
    (block,) = blocks(session)
    assert block.payload["tipo"] == "continuita"
    assert issues(session, "saldi_non_continui") == 1
    problem = bank_data_problem(session, cfg, tenant, DAY)
    assert problem and "08/05/2026" in problem and "12/05/2026" in problem


def test_sblocco_nessun_movimento(session, cfg, tenant, tmp_path):
    from app.reconciliation.bank_data import release_block

    load(session, cfg, tenant, tmp_path, "camt053_orobica_20260508.xml")
    load(session, cfg, tenant, tmp_path, "camt053_orobica_20260512.xml")
    (block,) = blocks(session)
    release_block(session, tenant, block.id, "Giulia", "nessun_movimento",
                  "La banca conferma: l'11/5 nessun movimento, saldo ritoccato per interessi",
                  on=DAY)  # fmt: skip
    assert bank_data_problem(session, cfg, tenant, DAY) is None
    released = session.scalars(
        select(Event).where(Event.event_type == "bank_statement_block_released")
    ).one()
    assert released.actor == "Giulia" and "nessun movimento" in released.reason.lower()
    assert released.payload["blocco"] == block.id
    assert released.payload["motivo"] == "nessun_movimento"


def test_sblocco_reimportato(session, cfg, tenant, tmp_path):
    from app.reconciliation.bank_data import release_block

    load(session, cfg, tenant, tmp_path, "camt053_non_quadra.xml")
    (block,) = blocks(session)
    release_block(session, tenant, block.id, "Giulia", "reimportato",
                  "Riesportato dall'home banking senza filtri", on=DAY)  # fmt: skip
    assert "non quadra" not in (bank_data_problem(session, cfg, tenant, DAY) or "")


def test_sblocco_richiede_nome_motivo_e_nota(session, cfg, tenant, tmp_path):
    from app.reconciliation.bank_data import BankDataError, release_block

    load(session, cfg, tenant, tmp_path, "camt053_non_quadra.xml")
    (block,) = blocks(session)
    for who, why, note in (("Giulia", "nessun_movimento", "  "), ("", "reimportato", "ok"),
                           ("Giulia", "boh", "ok")):  # fmt: skip
        with pytest.raises(BankDataError):
            release_block(session, tenant, block.id, who, why, note, on=DAY)
    release_block(session, tenant, block.id, "Giulia", "reimportato", "ok", on=DAY)
    with pytest.raises(BankDataError):  # già sbloccato
        release_block(session, tenant, block.id, "Giulia", "reimportato", "ok", on=DAY)


def test_reimportare_lo_stesso_file_non_crea_altri_blocchi(session, cfg, tenant, tmp_path):
    load(session, cfg, tenant, tmp_path, "camt053_non_quadra.xml")
    load(session, cfg, tenant, tmp_path, "camt053_non_quadra.xml")
    assert len(blocks(session)) == 1


def test_conto_non_obbligatorio_non_blocca(session, cfg, tenant, tmp_path):
    accounts = tuple(replace(a, statement_required=False) for a in cfg.bank_accounts)
    cfg = replace(cfg, bank_accounts=accounts)
    load(session, cfg, tenant, tmp_path, "camt053_non_quadra.xml")
    assert len(blocks(session)) == 1  # registrato comunque
    assert bank_data_problem(session, cfg, tenant, date(2026, 5, 11)) is None
