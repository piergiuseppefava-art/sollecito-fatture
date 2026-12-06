"""Lettura dei file senza database: FatturaPA, p7m, CSV, regole sulle rate, configurazione."""

import copy
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from lxml import etree

from app.config import CONFIG_DIR, ConfigError, CsvFormat, load_tenant_config
from app.identifiers import normalize_vat
from app.importers.csv_mapping import CsvError, parse_date, parse_decimal, read_rows
from app.importers.documents import ParsedDocument, ParsedInstallment, ParsedParty
from app.importers.fatturapa import FatturaPAError, read_fatturapa
from app.importers.invoices import document_total, plan_installments
from app.importers.p7m import P7mError, unwrap_p7m

FIXTURES = Path(__file__).parents[1] / "fixtures"
XML = (FIXTURES / "fattura.xml").read_bytes()
NS = "{http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2}"


def _tree() -> etree._Element:
    return etree.fromstring(XML)


def _bytes(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


# --- FatturaPA ------------------------------------------------------------------------


def test_lettura_fattura():
    docs, xsd_errors = read_fatturapa(XML)
    assert xsd_errors == []
    (doc,) = docs
    assert doc.supplier_vat == ("IT", "20726040288")
    assert (doc.document_type, doc.number, doc.issue_date) == (
        "TD01",
        "2003/2025",
        date(2025, 11, 3),
    )
    assert doc.total == doc.summary_total
    assert doc.has_payment_data and doc.installments
    assert sum(i.amount for i in doc.installments) == doc.total
    assert doc.customer.vat_country == "IT" and doc.customer.legal_name


def test_piu_documenti_nello_stesso_file():
    root = _tree()
    body = root.find("FatturaElettronicaBody")
    second = copy.deepcopy(body)
    second.find("DatiGenerali/DatiGeneraliDocumento/Numero").text = "9999/2025"
    root.append(second)
    docs, _ = read_fatturapa(_bytes(root))
    assert [d.number for d in docs] == ["2003/2025", "9999/2025"]
    assert [d.source_ref for d in docs] == ["body 1", "body 2"]


def test_totale_mancante_calcolato_dal_riepilogo():
    root = _tree()
    dgd = root.find("FatturaElettronicaBody/DatiGenerali/DatiGeneraliDocumento")
    expected = Decimal(dgd.find("ImportoTotaleDocumento").text)
    dgd.remove(dgd.find("ImportoTotaleDocumento"))
    (doc,), _ = read_fatturapa(_bytes(root))
    total, issues = document_total(doc)
    assert total == expected
    assert [i.code for i in issues] == ["totale_da_riepilogo"]


def test_elementi_con_namespace_letti_comunque_ma_segnalati():
    """Alcuni file reali qualificano anche gli elementi interni: non validi per l'XSD."""
    root = _tree()
    for el in root.iter():
        if isinstance(el.tag, str) and not el.tag.startswith("{"):
            el.tag = NS + el.tag
    docs, xsd_errors = read_fatturapa(_bytes(root))
    assert docs[0].number == "2003/2025"
    assert xsd_errors


def test_dato_indispensabile_mancante():
    root = _tree()
    dgd = root.find("FatturaElettronicaBody/DatiGenerali/DatiGeneraliDocumento")
    dgd.remove(dgd.find("Numero"))
    with pytest.raises(FatturaPAError, match="Numero"):
        read_fatturapa(_bytes(root))
    with pytest.raises(FatturaPAError, match="ben formato"):
        read_fatturapa(b"<FatturaElettronica><non chiuso")


# --- p7m --------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["fattura.xml.p7m", "fattura_base64.xml.p7m"])
def test_p7m_der_e_base64(name):
    assert unwrap_p7m((FIXTURES / name).read_bytes()) == XML


def test_p7m_non_valido():
    with pytest.raises(P7mError):
        unwrap_p7m(b"questo non e' un p7m")
    with pytest.raises(P7mError):
        unwrap_p7m(b"\x30\x03\x02\x01\x00")


# --- regole sulle rate ------------------------------------------------------------------


def _doc(installments, has_payment_data=True, doc_type="TD01") -> ParsedDocument:
    return ParsedDocument(
        source_ref="body 1",
        supplier_vat=("IT", "20726040288"),
        customer=ParsedParty("Cliente"),
        document_type=doc_type,
        number="1/2026",
        issue_date=date(2026, 3, 15),
        currency="EUR",
        total=Decimal("1220.00"),
        has_payment_data=has_payment_data,
        installments=installments,
    )


def _inst(seq, due, amount, method="MP05"):
    return ParsedInstallment(seq, due, Decimal(amount) if amount else None, method)


def test_rate_corrette():
    doc = _doc([_inst(1, date(2026, 5, 31), "610.00"), _inst(2, date(2026, 6, 30), "610.00")])
    rows, issues = plan_installments(doc, doc.total, 365)
    assert [(r.seq, r.due_date, r.amount) for r in rows] == [
        (1, date(2026, 5, 31), Decimal("610.00")),
        (2, date(2026, 6, 30), Decimal("610.00")),
    ]
    assert issues == []


def test_senza_dati_pagamento_rata_unica_senza_scadenza():
    rows, issues = plan_installments(_doc([], has_payment_data=False), Decimal("1220.00"), 365)
    assert [(r.seq, r.due_date, r.amount) for r in rows] == [(1, None, Decimal("1220.00"))]
    assert [i.code for i in issues] == ["senza_dati_pagamento"]


def test_rate_che_non_quadrano_rata_unica_pari_al_totale():
    doc = _doc([_inst(1, date(2026, 5, 31), "1000.00", "MP12")])  # IVA dimenticata
    rows, issues = plan_installments(doc, doc.total, 365)
    assert [(r.due_date, r.amount, r.payment_method) for r in rows] == [
        (None, Decimal("1220.00"), "MP12")
    ]
    assert [i.code for i in issues] == ["rate_non_quadrano"]


@pytest.mark.parametrize("due", [date(2026, 3, 1), date(2036, 5, 31)])
def test_scadenza_non_plausibile_scartata(due):
    rows, issues = plan_installments(_doc([_inst(1, due, "1220.00")]), Decimal("1220.00"), 365)
    assert rows[0].due_date is None and rows[0].amount == Decimal("1220.00")
    assert [i.code for i in issues] == ["scadenza_non_plausibile"]


def test_nota_di_credito_senza_rate():
    doc = _doc([_inst(1, date(2026, 5, 31), "1220.00")], doc_type="TD04")
    assert plan_installments(doc, doc.total, 365) == ([], [])


# --- CSV e identificativi ---------------------------------------------------------------


def test_importi_e_date_nei_formati_configurati():
    it = CsvFormat(date_format="%d/%m/%Y", decimal_separator=",", thousands_separator=".")
    iso = CsvFormat(date_format="%Y-%m-%d", decimal_separator=".", thousands_separator="")
    assert parse_decimal("1.234,56", it) == Decimal("1234.56")
    assert parse_decimal("1234.5", iso) == Decimal("1234.50")
    assert parse_date("31/01/2026", it) == date(2026, 1, 31)
    assert parse_date("2026-01-31", iso) == date(2026, 1, 31)
    for bad in ("12,345", "abc"):
        with pytest.raises(CsvError):
            parse_decimal(bad, iso)
    with pytest.raises(CsvError):
        parse_date("2026-01-31", it)


def test_csv_colonne_mancanti_e_codifica(tmp_path):
    path = tmp_path / "f.csv"
    path.write_bytes("nome;città\nMünchen;Lyon\n".encode("latin-1"))
    fmt = CsvFormat(encoding="latin-1", columns={"name": "nome", "city": "città"})
    assert list(read_rows(path, fmt)) == [(2, {"nome": "München", "città": "Lyon"})]
    with pytest.raises(CsvError, match="colonne mancanti"):
        list(read_rows(path, CsvFormat(encoding="latin-1", columns={"x": "manca"})))
    with pytest.raises(CsvError, match="codifica"):
        list(read_rows(path, CsvFormat(encoding="utf-8", columns={})))


def test_normalizzazione_partita_iva():
    assert normalize_vat(None, "IT 207 260 40288") == ("IT", "20726040288")
    assert normalize_vat("de", "DE801253072") == ("DE", "801253072")
    assert normalize_vat("IT", "") == (None, None)


# --- configurazione ---------------------------------------------------------------------


def _write_config(tmp_path: Path, mutate) -> Path:
    data = yaml.safe_load((CONFIG_DIR / "lorvani.yaml").read_text(encoding="utf-8"))
    mutate(data)
    (tmp_path / "prova.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return tmp_path


def test_configurazione_lorvani():
    cfg = load_tenant_config("lorvani")
    assert cfg.account("padano").riba and cfg.due_date_max_days == 365
    assert {c.role for c in cfg.contacts} == {"administration", "sales"}


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda d: d["company"].pop("vat_number"), "company.vat_number"),
        (lambda d: d["company"].update(vat_number="12345678901"), "vat_number non valida"),
        (lambda d: d["bank_accounts"][0].update(iban="IT00X123"), "iban non valido"),
        (
            lambda d: d["imports"]["bank_statement_csv"]["accounts"].update({"x*.csv": "nessuno"}),
            "conto 'nessuno'",
        ),
        (
            lambda d: d["imports"]["customers_csv"]["contacts"][0].update(role="capo"),
            "role non valido",
        ),
        (lambda d: d["imports"]["invoices_csv"]["columns"].pop("number"), "mancano number"),
    ],
)
def test_configurazione_errata(tmp_path, mutate, match):
    with pytest.raises(ConfigError, match=match):
        load_tenant_config("prova", _write_config(tmp_path, mutate))
