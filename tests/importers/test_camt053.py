"""Estratti conto camt.053 (ISO 20022): lettura, importazione, data «aggiornato al».

Fixture in `tests/fixtures/estratti/`, scritte da noi e validate contro lo schema ufficiale
(`schemas/camt053/`). Il lavoro si considera chiuso solo con i file reali della banca del pilota.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from lxml import etree
from sqlalchemy import func, select

from app.config import load_tenant_config, sync_tenant
from app.importers.cli import import_bank
from app.models import BankTransaction, Event, ImportIssue

FIXTURES = Path(__file__).parents[1] / "fixtures" / "estratti"
OROBICA, PADANO = "IT79J0351211102000483908741", "IT98A0889953210000455006550"
HEADER = (
    "Data contabile;Data valuta;Dare;Avere;Divisa;Descrizione operazione;Causale;"
    "Ordinante/Beneficiario;IBAN controparte;Riferimento banca\n"
)


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg):
    return sync_tenant(session, cfg)


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def covered(session, iban):
    ev = session.scalars(
        select(Event)
        .where(Event.event_type == "bank_statement_covered", Event.payload["iban"].astext == iban)
        .order_by(Event.id.desc())
    ).first()
    return ev and (ev.payload["fino_al"], ev.payload["origine"])


def movements(session, iban=None):
    q = select(func.count(BankTransaction.id))
    if iban:
        q = q.where(BankTransaction.account_iban == iban)
    return session.scalar(q)


# --- lettura (funzioni pure) -------------------------------------------------------------


def test_fixture_valide_contro_lo_schema_ufficiale():
    schema = etree.XMLSchema(etree.parse(str(Path("schemas/camt053/camt.053.001.02.xsd"))))
    parser = etree.XMLParser(no_network=True, resolve_entities=False, load_dtd=False)
    for name in ("camt053_orobica_20260508.xml", "camt053_due_conti.xml"):
        assert schema.validate(etree.fromstring(fixture(name), parser)), name


def test_lettura_saldi_e_movimenti():
    from app.importers.bank_formats.camt053 import read_camt053

    (st,) = read_camt053(fixture("camt053_orobica_20260508.xml"))
    assert st.iban == OROBICA
    assert (st.opening, st.closing) == (Decimal("10000.00"), Decimal("11842.00"))
    assert st.closing_date == date(2026, 5, 8)
    assert st.skipped == 1  # il movimento non contabilizzato (PDNG) non si importa
    first, second, fee = st.entries
    assert first.amount == Decimal("1234.50") and fee.amount == Decimal("-2.50")
    assert first.booking_date == first.value_date == date(2026, 5, 8)
    assert first.description == "Saldo fattura 77/2026"
    assert (first.payer_name, first.payer_iban) == (
        "ROSSI IMPIANTI SRL",
        "IT60X0542811101000000123456",
    )
    assert first.bank_reference == "OR2605080001"
    assert "BONIFICO A VOSTRO FAVORE" in first.operation and "PMNT/RCDT/ESCT" in first.operation
    assert "COMMISSIONI" in fee.operation
    assert second.payer_iban is None


def test_versione_08_letta_allo_stesso_modo():
    from app.importers.bank_formats.camt053 import read_camt053

    a = read_camt053(fixture("camt053_orobica_20260508.xml"))
    b = read_camt053(fixture("camt053_v08.xml"))
    assert a == b


def test_formato_riconosciuto_dal_contenuto():
    from app.importers.bank_formats import detect_format

    assert detect_format(fixture("camt053_due_conti.xml")) == "camt053"
    assert detect_format(HEADER.encode()) == "csv"


def test_xml_con_entita_esterne_non_le_espande():
    from app.importers.bank_formats.camt053 import CamtError, read_camt053

    evil = (
        fixture("camt053_orobica_20260508.xml")
        .replace(
            b'<?xml version="1.0" encoding="UTF-8"?>',
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<!DOCTYPE d [<!ENTITY x SYSTEM "file:///etc/passwd">]>',
        )
        .replace(b"Saldo fattura 77/2026", b"&x;")
    )
    try:
        (st,) = read_camt053(evil)
    except CamtError:
        return
    assert "root" not in (st.entries[0].description or "")


# --- importazione ------------------------------------------------------------------------


def test_importazione_camt053(session, cfg, tenant, tmp_path):
    path = tmp_path / "camt053_orobica_20260508.xml"
    path.write_bytes(fixture(path.name))
    result = import_bank(session, cfg, tenant, path)
    assert result.status == "importato" and result.counts["movimenti"] == 3
    tx = session.scalars(
        select(BankTransaction).where(BankTransaction.bank_reference == "OR2605080001")
    ).one()
    assert (tx.account_iban, tx.amount, tx.payer_name) == (OROBICA, Decimal("1234.50"),
                                                            "ROSSI IMPIANTI SRL")  # fmt: skip
    assert covered(session, OROBICA) == ("2026-05-08", "saldo finale del file")
    again = import_bank(session, cfg, tenant, path)
    assert again.status == "già importato" and movements(session) == 3


def test_due_conti_e_giorno_senza_movimenti(session, cfg, tenant, tmp_path):
    """Il conto senza movimenti ha comunque il saldo finale: l'estratto vale per quel giorno."""
    path = tmp_path / "camt053_due_conti.xml"
    path.write_bytes(fixture(path.name))
    import_bank(session, cfg, tenant, path)
    assert movements(session, OROBICA) == 3 and movements(session, PADANO) == 0
    assert covered(session, PADANO) == ("2026-05-08", "saldo finale del file")


def test_conto_non_configurato_rifiutato(session, cfg, tenant, tmp_path):
    path = tmp_path / "x.xml"
    path.write_bytes(fixture("camt053_orobica_20260508.xml").replace(
        OROBICA.encode(), b"DE89370400440532013000"))  # fmt: skip
    result = import_bank(session, cfg, tenant, path)
    assert result.status == "rifiutato" and movements(session) == 0
    assert "non configurato" in result.issues[0].message


# --- stesso conto e stessi giorni in un altro formato -----------------------------------


def csv_statement(tmp_path, day: date) -> Path:
    path = tmp_path / f"estratto_conto_orobica_{day.isoformat()}.csv"
    path.write_text(HEADER + f"{day:%d/%m/%Y};{day:%d/%m/%Y};1,50;;EUR;COMMISSIONI;Spese;;;R1\n",
                    encoding="utf-8")  # fmt: skip
    return path


def test_camt_dopo_csv_degli_stessi_giorni_rifiutato(session, cfg, tenant, tmp_path):
    import_bank(session, cfg, tenant, csv_statement(tmp_path, date(2026, 5, 8)))
    path = tmp_path / "camt053_orobica_20260508.xml"
    path.write_bytes(fixture(path.name))
    result = import_bank(session, cfg, tenant, path)
    assert result.status == "rifiutato" and movements(session) == 1
    issue = session.scalars(select(ImportIssue).order_by(ImportIssue.id.desc())).first()
    assert issue.code == "estratto_in_altro_formato" and "csv" in issue.message


def test_csv_dopo_camt_degli_stessi_giorni_rifiutato(session, cfg, tenant, tmp_path):
    path = tmp_path / "camt053_orobica_20260508.xml"
    path.write_bytes(fixture(path.name))
    import_bank(session, cfg, tenant, path)
    result = import_bank(session, cfg, tenant, csv_statement(tmp_path, date(2026, 5, 8)))
    assert result.status == "rifiutato" and movements(session) == 3


def test_giorni_diversi_in_formati_diversi_ammessi(session, cfg, tenant, tmp_path):
    import_bank(session, cfg, tenant, csv_statement(tmp_path, date(2026, 5, 7)))
    path = tmp_path / "camt053_orobica_20260508.xml"
    path.write_bytes(fixture(path.name))
    assert import_bank(session, cfg, tenant, path).status == "importato"


# --- distinte con più operazioni ---------------------------------------------------------


def test_fixture_distinte_valida_contro_lo_schema():
    schema = etree.XMLSchema(etree.parse(str(Path("schemas/camt053/camt.053.001.02.xsd"))))
    parser = etree.XMLParser(no_network=True, resolve_entities=False, load_dtd=False)
    assert schema.validate(etree.fromstring(fixture("camt053_distinte.xml"), parser))


def test_distinta_divisa_se_gli_importi_sommano():
    from app.importers.bank_formats.camt053 import read_camt053

    (st,) = read_camt053(fixture("camt053_distinte.xml"))
    split = [e for e in st.entries if e.batch_reference == "PA-DIST-0001"]
    assert [(e.amount, e.bank_reference, e.payer_name) for e in split] == [
        (Decimal("500.00"), "PA2605080001", "ROSSI IMPIANTI SRL"),
        (Decimal("300.00"), "PA2605080002", "BIANCHI METALLI SPA"),
        (Decimal("200.00"), "PA2605080003", "VERDI SRL"),
    ]
    assert split[0].description == "EFF. N. 000101 SCAD. 08/05/2026 RIF. FT 77/2026"
    assert split[0].operation.startswith("ACCREDITO EFFETTO ")  # dell'operazione


def test_distinta_resta_intera_se_non_somma_o_senza_importi():
    from app.importers.bank_formats.camt053 import read_camt053

    (st,) = read_camt053(fixture("camt053_distinte.xml"))
    whole = [e for e in st.entries if e.batch_reference is None]
    assert [(e.amount, e.bank_reference) for e in whole] == [
        (Decimal("200.00"), "PA-DIST-0002"),
        (Decimal("120.00"), "PA-DIST-0003"),
    ]
    assert "EFF. N. 000104" in whole[0].description and "EFF. N. 000105" in whole[0].description
    assert len(st.entries) == 5


def test_distinta_importata_con_il_collegamento(session, cfg, tenant, tmp_path):
    path = tmp_path / "camt053_distinte.xml"
    path.write_bytes(fixture(path.name))
    result = import_bank(session, cfg, tenant, path)
    assert result.counts["movimenti"] == 5
    parts = session.scalars(
        select(BankTransaction)
        .where(BankTransaction.batch_reference == "PA-DIST-0001")
        .order_by(BankTransaction.id)
    ).all()
    assert [t.amount for t in parts] == [Decimal("500.00"), Decimal("300.00"), Decimal("200.00")]
    assert all("PA-DIST-0001" in t.source_ref for t in parts)
    assert not session.scalar(select(Event).where(Event.event_type == "bank_statement_broken"))
