"""Importazione nel database del dataset sintetico ridotto (criterio della Fase 3)."""

import csv
import dataclasses
import shutil
from collections import defaultdict
from pathlib import Path

import pytest
from lxml import etree
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import load_tenant_config, sync_tenant
from app.importers import cli, report
from app.importers.invoices import link_pending_credit_notes
from app.models import (
    BankTransaction,
    Contact,
    Customer,
    ImportIssue,
    Invoice,
    SourceFile,
    Tenant,
)
from app.models.enums import CREDIT_NOTE_TYPES, IssueSeverity

TABLES = [
    "customers",
    "contacts",
    "invoices",
    "installments",
    "bank_transactions",
    "source_files",
    "import_issues",
    "events",
]


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session: Session, cfg) -> Tenant:
    return sync_tenant(session, cfg)


def _csv(path: Path, delimiter: str = ",") -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter=delimiter))


def _scenario_docs(dataset: Path, case: str) -> set[str]:
    return {
        doc
        for s in _csv(dataset / "verita" / "scenari.csv")
        if s["caso"] == case
        for doc in s["documenti"].split()
    }


def _snapshot(session: Session, tenant_id: int) -> dict[str, tuple]:
    out = {}
    for table in TABLES:
        out[table] = session.execute(
            text(
                f"SELECT count(*), md5(coalesce(string_agg(x::text, '|' ORDER BY x.id), '')) "
                f"FROM {table} x WHERE tenant_id = :t"
            ),
            {"t": tenant_id},
        ).one()
    return out


def _documents_state(session: Session, tenant_id: int) -> list[tuple]:
    """Fatture e rate in forma confrontabile tra aziende diverse (senza id)."""
    rows = session.execute(
        text(
            """
            SELECT i.document_type, i.number, i.issue_date, i.total_amount, c.vat_country,
                   c.vat_number, i.related_document_number, r.number AS related,
                   coalesce(json_agg(json_build_array(n.seq, n.due_date, n.due_date_source,
                            n.amount, n.payment_method, n.iban) ORDER BY n.seq)
                            FILTER (WHERE n.id IS NOT NULL), '[]')::text
            FROM invoices i
            JOIN customers c ON c.tenant_id = i.tenant_id AND c.id = i.customer_id
            LEFT JOIN invoices r ON r.tenant_id = i.tenant_id AND r.id = i.related_invoice_id
            LEFT JOIN installments n ON n.tenant_id = i.tenant_id AND n.invoice_id = i.id
            WHERE i.tenant_id = :t
            GROUP BY i.id, c.id, r.number
            ORDER BY i.document_type, i.number, i.issue_date
            """
        ),
        {"t": tenant_id},
    )
    return [tuple(r) for r in rows]


def test_importazione_completa_del_dataset(session, cfg, tenant, small_dataset):
    results = cli.import_dataset(session, cfg, tenant, small_dataset)
    assert {r.status for r in results} == {"importato"}

    rate = _csv(small_dataset / "verita" / "rate_al_riferimento.csv")
    invoices = {(r["fattura_numero"], r["fattura_data"]) for r in rate}
    t = tenant.id
    count = lambda q: session.scalar(select(func.count()).select_from(q).where(q.tenant_id == t))  # noqa: E731
    assert count(Customer) == len(_csv(small_dataset / "anagrafica_clienti.csv", ";"))
    n_notes = session.scalar(
        select(func.count()).where(
            Invoice.tenant_id == t, Invoice.document_type.in_(CREDIT_NOTE_TYPES)
        )
    )
    assert count(Invoice) - n_notes == len(invoices)
    assert n_notes == len(list((small_dataset / "fatture").glob("*.xml"))) - len(invoices)
    movements = _csv(small_dataset / "verita" / "movimenti.csv")
    assert count(BankTransaction) == len(movements)
    # Tutte le note di credito collegate alla fattura rettificata.
    assert not session.scalar(
        select(func.count()).where(
            Invoice.tenant_id == t,
            Invoice.document_type.in_(CREDIT_NOTE_TYPES),
            Invoice.related_invoice_id.is_(None),
        )
    )
    # Nessun errore; lo scadenzario del gestionale coincide con gli XML.
    errors = session.scalars(
        select(ImportIssue.code).where(
            ImportIssue.tenant_id == t, ImportIssue.severity == IssueSeverity.ERROR
        )
    ).all()
    assert errors == []
    schedule = next(r for r in results if r.path.name == "scadenzario_gestionale.csv")
    assert schedule.counts["documenti già presenti"] == len(
        list((small_dataset / "fatture").glob("*.xml"))
    )
    assert "documenti già presenti con dati diversi" not in schedule.counts


def test_il_report_trova_tutte_e_sole_le_anomalie_iniettate(session, cfg, tenant, small_dataset):
    cli.import_dataset(session, cfg, tenant, small_dataset)
    lines = report.build_report(session, cfg, tenant)
    found: dict[str, set[str]] = defaultdict(set)
    for line in lines:
        found[line.code].add(line.document or line.customer_code)
    for case in ("senza_dati_pagamento", "scadenza_non_plausibile", "rate_non_quadrano"):
        assert found[case] == _scenario_docs(small_dataset, case), case
    expected_customers = {
        s["codice_cliente"]
        for s in _csv(small_dataset / "verita" / "scenari.csv")
        if s["caso"] == "senza_email_amministrativa"
    }
    assert found["cliente_senza_email_amministrativa"] == expected_customers
    # Nessun'altra anomalia di gravità warning o error.
    allowed = {
        "senza_dati_pagamento",
        "scadenza_non_plausibile",
        "rate_non_quadrano",
        "cliente_senza_email_amministrativa",
    }
    assert {line.code for line in lines if line.severity != IssueSeverity.INFO} <= allowed


def test_reimportare_non_cambia_nulla(session, cfg, tenant, small_dataset):
    cli.import_dataset(session, cfg, tenant, small_dataset)
    before = _snapshot(session, tenant.id)
    results = cli.import_dataset(session, cfg, tenant, small_dataset)
    assert {r.status for r in results} == {"già importato"}
    assert _snapshot(session, tenant.id) == before


def test_xml_e_scadenzario_csv_danno_lo_stesso_risultato(session, cfg, tenant, small_dataset):
    cli.import_invoices(session, cfg, tenant, [small_dataset / "fatture"])
    other_cfg = dataclasses.replace(cfg, slug="lorvani-csv", vat_number="00000000000")
    other = Tenant(
        slug="lorvani-csv", legal_name="Copia per il confronto", vat_number="00000000000"
    )
    session.add(other)
    session.flush()
    cli.import_invoices(session, other_cfg, other, [small_dataset / "scadenzario_gestionale.csv"])
    assert _documents_state(session, tenant.id) == _documents_state(session, other.id)


def test_ordine_anagrafica_e_fatture_indifferente(session, cfg, tenant, small_dataset):
    cli.import_invoices(session, cfg, tenant, [small_dataset / "fatture"])
    cli.import_customers(session, cfg, tenant, small_dataset / "anagrafica_clienti.csv")
    other_cfg = dataclasses.replace(cfg, slug="lorvani-b", vat_number="00000000000")
    other = Tenant(slug="lorvani-b", legal_name="Copia", vat_number="00000000000")
    session.add(other)
    session.flush()
    cli.import_customers(session, other_cfg, other, small_dataset / "anagrafica_clienti.csv")
    cli.import_invoices(session, other_cfg, other, [small_dataset / "scadenzario_gestionale.csv"])

    def customers(tid):
        fields = (
            Customer.erp_code,
            Customer.legal_name,
            Customer.vat_country,
            Customer.vat_number,
            Customer.tax_code,
            Customer.street,
            Customer.postal_code,
            Customer.city,
            Customer.province,
            Customer.country,
            Customer.pec,
            Customer.recipient_code,
            Customer.erp_payment_code,
        )
        return session.execute(
            select(*fields).where(Customer.tenant_id == tid).order_by(Customer.erp_code)
        ).all()

    assert customers(tenant.id) == customers(other.id)


def test_file_di_un_altra_azienda_rifiutato(session, cfg, tenant, small_dataset, tmp_path):
    source = sorted((small_dataset / "fatture").glob("*.xml"))[0]
    root = etree.fromstring(source.read_bytes())
    root.find(
        "FatturaElettronicaHeader/CedentePrestatore/DatiAnagrafici/IdFiscaleIVA/IdCodice"
    ).text = "01234567897"
    path = tmp_path / "altra.xml"
    path.write_bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8"))
    for _ in range(2):  # riprovare non duplica l'anomalia
        (result,) = cli.import_invoices(session, cfg, tenant, [path])
        assert result.status == "rifiutato"
        assert result.issues[0].code == "emittente_diverso"
    t = tenant.id
    assert not session.scalar(
        select(func.count()).select_from(Invoice).where(Invoice.tenant_id == t)
    )
    assert not session.scalar(
        select(func.count()).select_from(SourceFile).where(SourceFile.tenant_id == t)
    )
    assert (
        session.scalar(
            select(func.count()).select_from(ImportIssue).where(ImportIssue.tenant_id == t)
        )
        == 1
    )


def test_p7m_e_xml_dello_stesso_documento(session, cfg, tenant):
    fixtures = Path(__file__).parents[1] / "fixtures"
    results = cli.import_invoices(
        session, cfg, tenant, [fixtures / "fattura.xml.p7m", fixtures / "fattura.xml"]
    )
    assert [r.status for r in results] == ["importato", "importato"]
    assert results[0].counts["fatture"] == 1
    assert results[1].counts["documenti già presenti"] == 1


def test_documento_gia_presente_con_dati_diversi_non_sovrascritto(
    session, cfg, tenant, small_dataset, tmp_path
):
    cli.import_invoices(session, cfg, tenant, [small_dataset / "fatture"])
    lines = (
        (small_dataset / "scadenzario_gestionale.csv").read_text(encoding="latin-1").splitlines()
    )
    header, first = lines[0], lines[1].split(",")
    number = first[1]
    original = session.scalar(
        select(Invoice.total_amount).where(Invoice.tenant_id == tenant.id, Invoice.number == number)
    )
    rows = [line.split(",") for line in lines[1:] if line.split(",")[1] == number]
    for r in rows:
        r[7] = "1.00"  # totale cambiato
    path = tmp_path / "scadenzario_modificato.csv"
    path.write_text("\n".join([header] + [",".join(r) for r in rows]) + "\n", encoding="latin-1")
    (result,) = cli.import_invoices(session, cfg, tenant, [path])
    assert result.counts["documenti già presenti con dati diversi"] == 1
    assert [i.code for i in result.issues] == ["documento_diverso"]
    assert (
        session.scalar(
            select(Invoice.total_amount).where(
                Invoice.tenant_id == tenant.id, Invoice.number == number
            )
        )
        == original
    )


def test_nota_di_credito_prima_della_fattura(session, cfg, tenant, small_dataset, tmp_path):
    xml_files = sorted((small_dataset / "fatture").glob("*.xml"))
    note = next(p for p in xml_files if b"<TipoDocumento>TD04<" in p.read_bytes())
    cli.import_invoices(session, cfg, tenant, [note])
    stored = session.scalar(select(Invoice).where(Invoice.tenant_id == tenant.id))
    assert stored.related_invoice_id is None and stored.related_document_number
    cli.import_invoices(session, cfg, tenant, xml_files)
    session.refresh(stored)
    assert stored.related_invoice_id is not None
    assert link_pending_credit_notes(session, tenant) == 0


def test_estratti_conto_sovrapposti_e_righe_identiche(
    session, cfg, tenant, small_dataset, tmp_path
):
    statement = sorted(small_dataset.glob("estratto_conto_*.csv"))[0]
    lines = statement.read_text(encoding="utf-8").splitlines()
    (full,) = [cli.import_bank(session, cfg, tenant, statement)]
    assert full.counts["movimenti"] == len(lines) - 1
    # Secondo estratto: seconda metà del periodo più una riga ripetuta due volte.
    half = lines[len(lines) // 2 :]
    overlap = tmp_path / statement.name.replace(".csv", "_parziale.csv")
    overlap.write_text("\n".join([lines[0]] + half + [half[-1]]) + "\n", encoding="utf-8")
    result = cli.import_bank(session, cfg, tenant, overlap)
    assert result.status == "importato"
    assert result.counts["movimenti già presenti"] == len(half)
    assert result.counts["movimenti"] == 1  # la riga identica ripetuta è un secondo movimento


def test_conto_non_riconosciuto(session, cfg, tenant, small_dataset, tmp_path):
    statement = sorted(small_dataset.glob("estratto_conto_*.csv"))[0]
    path = tmp_path / "movimenti.csv"
    shutil.copy(statement, path)
    assert cli.import_bank(session, cfg, tenant, path).status == "rifiutato"
    assert cli.import_bank(session, cfg, tenant, path, account="orobica").status == "importato"


def test_referente_sparito_segnalato_non_cancellato(session, cfg, tenant, small_dataset, tmp_path):
    path = small_dataset / "anagrafica_clienti.csv"
    cli.import_customers(session, cfg, tenant, path)
    rows = _csv(path, ";")
    target = next(r for r in rows if r["email_commerciale"])
    old_email = target["email_commerciale"]
    target["email_commerciale"] = "nuovo.acquisti@" + old_email.split("@")[1]
    changed = tmp_path / "anagrafica_clienti.csv"
    with changed.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter=";", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    result = cli.import_customers(session, cfg, tenant, changed)
    assert result.counts["referenti creati"] == 1
    assert [i.code for i in result.issues if i.severity == IssueSeverity.INFO] == [
        "referente_non_piu_in_anagrafica"
    ]
    old = session.scalar(
        select(Contact).where(Contact.tenant_id == tenant.id, Contact.email == old_email)
    )
    assert old.active


def test_codice_gestionale_con_partita_iva_diversa_non_abbina(
    session, cfg, tenant, small_dataset, tmp_path
):
    """Stesso codice cliente ma P.IVA diversa: non è lo stesso cliente, nel dubbio anomalia."""
    path = small_dataset / "anagrafica_clienti.csv"
    cli.import_customers(session, cfg, tenant, path)
    rows = _csv(path, ";")
    first = rows[0]
    original_vat = first["partita_iva"]
    first["partita_iva"] = "01234567897"  # altra P.IVA, stesso codice_cliente
    changed = tmp_path / "anagrafica_clienti.csv"
    with changed.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter=";", lineterminator="\n")
        w.writeheader()
        w.writerows([first])
    result = cli.import_customers(session, cfg, tenant, changed)
    assert [i.code for i in result.issues] == ["codice_cliente_conflitto"]
    stored = session.scalar(
        select(Customer).where(
            Customer.tenant_id == tenant.id, Customer.erp_code == first["codice_cliente"]
        )
    )
    assert stored.vat_number == original_vat


# --- statistiche del pianificatore dopo l'importazione ---------------------------------------


def _estimated(session, table: str) -> float:
    """Righe stimate dal pianificatore: le cambia solo ANALYZE. I dati del test non sono
    salvati, quindi l'autovacuum non li vede: se la stima è giusta, l'ha fatto l'import."""
    return session.scalar(text("SELECT reltuples FROM pg_class WHERE oid = CAST(:t AS regclass)"),
                          {"t": table})  # fmt: skip


def _rows(session, table: str) -> int:
    return session.scalar(text(f"SELECT count(*) FROM {table}"))  # noqa: S608 (nome fisso)


def test_statistiche_aggiornate_dopo_le_fatture_e_gli_estratti(session, cfg, tenant,
                                                               small_dataset):  # fmt: skip
    """Senza statistiche, subito dopo un'importazione grande, gli elenchi passano da 25 ms a
    9 s (blocco 2 della terza revisione): ogni importazione fa ANALYZE alla fine."""
    files = cli.dataset_files(cfg, small_dataset)
    cli.import_invoices(session, cfg, tenant, files["fatture"])
    for table in ("invoices", "installments"):
        assert _estimated(session, table) == _rows(session, table) > 0, table
    cli.import_bank(session, cfg, tenant, files["estratti"][0])
    assert _estimated(session, "bank_transactions") == _rows(session, "bank_transactions") > 0


def test_statistiche_aggiornate_dopo_il_dataset_con_la_riconciliazione(session, cfg, tenant,
                                                                     small_dataset):  # fmt: skip
    cli.import_dataset(session, cfg, tenant, small_dataset)
    for table in ("customers", "invoices", "installments", "bank_transactions", "allocations"):
        assert _estimated(session, table) == _rows(session, table) > 0, table
