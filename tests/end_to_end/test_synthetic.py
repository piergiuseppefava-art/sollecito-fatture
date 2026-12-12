"""Test del generatore del dataset sintetico (Fase 2). Non usano il database."""

import csv
import json
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from random import Random

import pytest

from app.importers.fatturapa_schema import validation_errors
from synthetic import generate as gen
from synthetic.customers import allocate_counts
from synthetic.ids import (
    iban_it,
    is_valid_iban,
    is_valid_piva,
    is_valid_vat,
    random_iban_it,
    random_piva,
)
from synthetic.params import HARD_CASES, Params
from synthetic.terms import due_dates, parse_terms, schedule
from synthetic.util import next_business_day, split_amount
from synthetic.validate import validate_dataset

SEED = 7


# --- identificativi --------------------------------------------------------------------


def test_iban_italiano_esempio_ufficiale():
    # IBAN di esempio delle specifiche italiane: verifica CIN e cifre di controllo.
    assert iban_it("05428", "11101", "000000123456") == "IT60X0542811101000000123456"


def test_identificativi_generati_validi_e_cifra_sbagliata_rifiutata():
    rng = Random(1)
    for _ in range(200):
        piva = random_piva(rng)
        assert is_valid_piva(piva)
        wrong = piva[:10] + str((int(piva[10]) + 1) % 10)
        assert not is_valid_piva(wrong)
        iban = random_iban_it(rng, "03512")
        assert is_valid_iban(iban)
        assert not is_valid_iban(iban[:-1] + str((int(iban[-1]) + 1) % 10))


def test_partite_iva_ue_esempi_pubblicati():
    assert is_valid_vat("DE", "136695976")
    assert is_valid_vat("FR", "40303265045")
    assert not is_valid_vat("DE", "136695975")


# --- termini e calendario ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "issue", "expected"),
    [
        ("30DF", date(2026, 1, 31), [date(2026, 3, 2)]),
        ("30DF", date(2028, 1, 31), [date(2028, 3, 1)]),  # anno bisestile
        ("60FM", date(2026, 3, 15), [date(2026, 5, 31)]),
        # data + 60 giorni = 1/3/2027, poi fine mese. Con l'altra convenzione (2 mesi
        # commerciali dopo il mese della fattura, poi fine mese) sarebbe il 28/2.
        ("60FM", date(2026, 12, 31), [date(2027, 3, 31)]),
        ("90FM", date(2026, 11, 30), [date(2027, 2, 28)]),
        ("60-120FM", date(2026, 3, 15), [date(2026, 5, 31), date(2026, 7, 31)]),
    ],
)
def test_scadenze(code, issue, expected):
    assert due_dates(parse_terms(code), issue) == expected


def test_codice_termini_non_valido():
    for code in ("60", "60XX", "120-60FM", ""):
        with pytest.raises(ValueError):
            parse_terms(code)


def test_rate_sommano_al_totale():
    total = Decimal("1000.01")
    parts = split_amount(total, 3)
    assert sum(parts) == total and parts == [Decimal("333.34")] * 2 + [Decimal("333.33")]
    sched = schedule(parse_terms("60-120FM"), date(2026, 3, 15), Decimal("1220.00"))
    assert [a for _, a in sched] == [Decimal("610.00"), Decimal("610.00")]


def test_giorno_lavorativo_ferragosto_e_natale():
    assert next_business_day(date(2026, 8, 15)) == date(2026, 8, 17)  # sabato festivo
    # Natale (gio), Santo Stefano (ven), poi il fine settimana
    assert next_business_day(date(2025, 12, 25)) == date(2025, 12, 29)


def test_quote_dei_profili():
    counts = allocate_counts(40, Params().profile_shares)
    assert counts == {"puntuale": 20, "lieve": 10, "cronico": 6, "problematico": 4}
    assert sum(allocate_counts(15, Params().profile_shares).values()) == 15


# --- dataset generato -------------------------------------------------------------------


@pytest.fixture(scope="module")
def dataset(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("synthetic") / f"seed-{SEED}"
    gen.generate(SEED, Params.small(), out)
    return out


def _csv(path: Path, delimiter: str = ",") -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter=delimiter))


def _bank_rows(dataset: Path) -> dict[tuple[str, str], dict[str, str]]:
    rows = {}
    for path in dataset.glob("estratto_conto_*.csv"):
        account = path.stem.removeprefix("estratto_conto_")
        for row in _csv(path, ";"):
            rows[(account, row["Riferimento banca"])] = row
    return rows


def _scenarios(dataset: Path, case: str) -> list[dict[str, str]]:
    rows = [s for s in _csv(dataset / "verita" / "scenari.csv") if s["caso"] == case]
    assert rows, f"nessuno scenario {case}"
    return rows


def _movements(scenario: dict[str, str]) -> list[tuple[str, str]]:
    return [tuple(m.split(":")) for m in scenario["movimenti"].split()]


def test_dataset_valido(dataset):
    """Criterio della fase: XML validi contro l'XSD ufficiale e verità coerente."""
    assert validate_dataset(dataset) == []
    assert len(list((dataset / "fatture").glob("*.xml"))) > 100


def test_deterministico(dataset, tmp_path):
    gen.generate(SEED, Params.small(), tmp_path / "again")
    first = json.loads((dataset / "manifest.json").read_text())
    again = json.loads((tmp_path / "again" / "manifest.json").read_text())
    assert first["files"] == again["files"]
    gen.generate(SEED + 1, Params.small(), tmp_path / "other")
    other = json.loads((tmp_path / "other" / "manifest.json").read_text())
    assert other["files"] != first["files"]


def test_tutti_i_casi_difficili_presenti(dataset):
    manifest = json.loads((dataset / "manifest.json").read_text())
    for case in HARD_CASES:
        assert manifest["casi"][case] >= Params.small().hard_case_min, case


def test_profili_e_termini(dataset):
    profiles = _csv(dataset / "verita" / "profili_clienti.csv")
    expected = allocate_counts(len(profiles), Params.small().profile_shares)
    got = defaultdict(int)
    for p in profiles:
        got[p["profilo"]] += 1
    assert dict(got) == expected
    assert {p["termini"] for p in profiles} >= {"30DF", "60FM", "90FM", "60-120FM"}
    assert {p["modalita"] for p in profiles} == {"MP05", "MP12"}


def test_xsd_rifiuta_documento_alterato(dataset):
    path = sorted((dataset / "fatture").glob("*.xml"))[0]
    data = path.read_bytes().replace(b"<TipoDocumento>TD01<", b"<TipoDocumento>TD99<")
    assert validation_errors(data)


def test_cumulativo_mese(dataset):
    bank = _bank_rows(dataset)
    allocs = _csv(dataset / "verita" / "allocazioni.csv")
    for s in _scenarios(dataset, "cumulativo_mese"):
        (key,) = _movements(s)
        paid = [a for a in allocs if (a["conto"], a["riferimento"]) == key]
        assert len(paid) >= 4
        assert "/" not in bank[key]["Causale"]  # nessun numero fattura nella causale


def test_numero_scritto_male(dataset):
    bank = _bank_rows(dataset)
    for s in _scenarios(dataset, "numero_scritto_male"):
        number = s["documenti"].split()[0].split(":")[1]
        (key,) = _movements(s)
        assert number not in bank[key]["Causale"]


def test_pagatore_gruppo(dataset):
    bank = _bank_rows(dataset)
    customers = {c["codice_cliente"]: c for c in _csv(dataset / "anagrafica_clienti.csv", ";")}
    profiles = {p["codice_cliente"]: p for p in _csv(dataset / "verita" / "profili_clienti.csv")}
    for s in _scenarios(dataset, "pagatore_gruppo"):
        customer, profile = customers[s["codice_cliente"]], profiles[s["codice_cliente"]]
        assert profile["pagatore_terzo_piva"] != customer["partita_iva"]
        (key,) = _movements(s)
        assert bank[key]["IBAN controparte"] == profile["pagatore_terzo_iban"]


def test_riba_insoluta_annulla_l_allocazione(dataset):
    bank = _bank_rows(dataset)
    allocs = _csv(dataset / "verita" / "allocazioni.csv")
    cancelled = [a for a in allocs if a["stato"] == "annullata"]
    assert cancelled
    for a in cancelled:
        debit = bank[(a["conto"], a["annullata_da"])]
        assert debit["Descrizione operazione"] == "INSOLUTO EFFETTO RIBA"
        assert debit["Dare"].replace(".", "").replace(",", ".") == a["importo"]


def test_pagamento_doppio_non_alloca_il_secondo(dataset):
    allocs = _csv(dataset / "verita" / "allocazioni.csv")
    allocated = {(a["conto"], a["riferimento"]) for a in allocs}
    for s in _scenarios(dataset, "pagamento_doppio"):
        credits = [m for m in _movements(s)]
        # primo bonifico, secondo bonifico identico, eventuale restituzione
        assert len(credits) >= 2
        assert credits[0] in allocated and credits[1] not in allocated


def test_spese_trattenute_lasciano_un_piccolo_residuo(dataset):
    rate = _csv(dataset / "verita" / "rate_al_riferimento.csv")
    with_fees = [r for r in rate if "spese_trattenute" in r["casi"].split("|")]
    assert with_fees
    for r in with_fees:
        assert Decimal("0") < Decimal(r["residuo"]) <= Decimal("15.00")


def test_nota_di_credito_su_fattura_scaduta(dataset):
    rate = {r["fattura_numero"]: r for r in _csv(dataset / "verita" / "rate_al_riferimento.csv")}
    allocs = _csv(dataset / "verita" / "allocazioni.csv")
    for s in _scenarios(dataset, "nc_su_scaduta"):
        docs = dict(d.split(":") for d in s["documenti"].split())
        nc = next(a for a in allocs if a["nc_numero"] == docs["TD04"])
        assert nc["nc_data"] > rate[docs["TD01"]]["scadenza"]


def test_non_sovrascrive_cartelle_estranee(tmp_path):
    (tmp_path / "file.txt").write_text("dati da non perdere")
    with pytest.raises(SystemExit):
        gen.main(["--small", "--out", str(tmp_path), "--force"])
    assert (tmp_path / "file.txt").exists()
    with pytest.raises(SystemExit):
        gen.main(["--small", "--out", str(tmp_path)])


def test_estratti_camt053_stessi_movimenti_del_csv(dataset, tmp_path):
    """Stesso seed con gli estratti in camt.053: XML validi, saldi che quadrano e continuano
    (controllo indipendente di validate), e movimenti letti dall'applicazione identici al
    CSV campo per campo. Il resto del dataset è identico byte per byte."""
    from app.importers.bank_formats.camt053 import read_camt053

    out = tmp_path / "camt053"
    manifest = gen.generate(SEED, Params.small(), out, "camt053")
    assert manifest["estratti"] == "camt053"
    assert validate_dataset(out) == []
    base = json.loads((dataset / "manifest.json").read_text())["files"]
    same = {k: v for k, v in manifest["files"].items() if not k.startswith("estratto_conto_")}
    assert same == {k: v for k, v in base.items() if not k.startswith("estratto_conto_")}

    rows = _bank_rows(dataset)
    ibans = {a["key"]: a["iban"] for a in gen.load_tenant("lorvani")["bank_accounts"]}
    parsed = {}
    for account, iban in ibans.items():
        statements = read_camt053((out / f"estratto_conto_{account}.xml").read_bytes())
        assert {st.iban for st in statements} == {iban}
        for st in statements:
            for e in st.entries:
                parsed[(account, e.bank_reference)] = e
    assert parsed.keys() == rows.keys()
    for key, row in rows.items():
        e = parsed[key]
        amount = Decimal((row["Avere"] or "-" + row["Dare"]).replace(".", "").replace(",", "."))
        assert e.amount == amount, key
        assert e.booking_date.strftime("%d/%m/%Y") == row["Data contabile"]
        assert e.value_date.strftime("%d/%m/%Y") == row["Data valuta"]
        assert (e.description or "") == row["Causale"]
        assert (e.payer_name or "") == row["Ordinante/Beneficiario"]
        assert (e.payer_iban or "") == row["IBAN controparte"]
        assert e.operation.startswith(row["Descrizione operazione"])


def test_nomi_coperti_stessi_dati(small_dataset, tmp_path):
    """Con i nomi coperti cambiano solo i nomi: stessi conteggi, stessi casi, stessi importi."""
    out = tmp_path / "coperto"
    manifest = gen.generate(11, Params.small(), out, masked=True)
    plain = json.loads((small_dataset / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["counts"] == plain["counts"] and manifest["casi"] == plain["casi"]
    assert manifest["nomi_coperti"] is True
    assert validate_dataset(out) == []

    def registry(folder: Path) -> list[dict]:
        with open(folder / "anagrafica_clienti.csv", encoding="utf-8") as f:
            return list(csv.DictReader(f, delimiter=";"))

    before, after = registry(small_dataset), registry(out)
    assert [r["partita_iva"] for r in before] == [r["partita_iva"] for r in after]
    names = [r["ragione_sociale"] for r in after]
    assert all(n.startswith("Cliente ") for n in names) and len(set(names)) == len(names)
    assert all(r["referente_amministrativo"] in ("", f"Referente {r['ragione_sociale'].split()[1]}")
               for r in after)  # fmt: skip
    statements = " ".join(p.read_text(encoding="utf-8") for p in out.glob("estratto_conto_*.csv"))
    for r in before:  # nessun cognome dei nomi originali negli estratti conto
        surname = r["ragione_sociale"].split()[0].upper()
        if len(surname) > 4 and surname not in {"CONSTRUCTIONS", "STAHLBAU"}:
            assert surname not in statements, surname
    assert "SANGALLI" not in statements and "FORNITORE " in statements


def test_scala_moltiplica_le_dimensioni_non_le_quote():
    """`--scala N` (misure del blocco 2): N volte clienti, fatture e fatturato; stessi mesi,
    termini e quote, quindi lo stesso tipo di dati, solo di più."""
    base = Params()
    big = base.scaled(10)
    assert (big.n_customers, big.n_foreign) == (400, 20)
    assert big.invoices_per_month == (1500, 2500)
    assert big.annual_revenue == base.annual_revenue * 10
    assert (big.months, big.terms_mix, big.profile_shares) == (
        base.months, base.terms_mix, base.profile_shares)  # fmt: skip
    assert base.scaled(1) == base
