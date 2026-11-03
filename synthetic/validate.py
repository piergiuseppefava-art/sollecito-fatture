"""Validazione di un dataset generato, rileggendo i file (non gli oggetti del generatore).

    uv run python -m synthetic.validate data/synthetic/seed-42

Controlla: XSD FatturaPA, coerenza aritmetica dei documenti, cifre di controllo di P.IVA e
IBAN, coerenza del file di verità con estratti conto e fatture, copertura dei casi difficili.
"""

import csv
import json
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from lxml import etree

from app.importers.fatturapa_schema import validation_errors
from synthetic.ids import is_valid_iban, is_valid_vat
from synthetic.params import HARD_CASES
from synthetic.util import q2

# Anomalie volute: per questi documenti la somma delle rate può non tornare.
INTENTIONAL_PAYMENT_ANOMALIES = {"senza_dati_pagamento", "rate_non_quadrano"}


def _d(text: str) -> Decimal:
    return Decimal(text)


def _it_amount(text: str) -> Decimal:
    return Decimal(text.replace(".", "").replace(",", ".")) if text else Decimal(0)


def _read_csv(path: Path, delimiter: str = ",") -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter=delimiter))


def check_xml(path: Path, anomalies: dict[str, set[str]]) -> tuple[list[str], tuple]:
    """Errori del singolo XML e chiave del documento (tipo, numero, data)."""
    data = path.read_bytes()
    errors = [f"{path.name}: XSD {e}" for e in validation_errors(data)]
    root = etree.fromstring(data)
    h = root.find("FatturaElettronicaHeader")
    b = root.find("FatturaElettronicaBody")
    dgd = b.find("DatiGenerali/DatiGeneraliDocumento")
    key = (dgd.findtext("TipoDocumento"), dgd.findtext("Numero"), dgd.findtext("Data"))

    ced = h.find("CedentePrestatore/DatiAnagrafici/IdFiscaleIVA")
    ces = h.find("CessionarioCommittente/DatiAnagrafici/IdFiscaleIVA")
    for label, idf in (("cedente", ced), ("cessionario", ces)):
        if not is_valid_vat(idf.findtext("IdPaese"), idf.findtext("IdCodice")):
            errors.append(f"{path.name}: P.IVA {label} non valida {idf.findtext('IdCodice')}")

    by_rate: dict[Decimal, Decimal] = defaultdict(Decimal)
    for line in b.iterfind("DatiBeniServizi/DettaglioLinee"):
        qty, price = _d(line.findtext("Quantita")), _d(line.findtext("PrezzoUnitario"))
        total = _d(line.findtext("PrezzoTotale"))
        if q2(qty * price) != total:
            errors.append(
                f"{path.name}: riga {line.findtext('NumeroLinea')} {qty}x{price}!={total}"
            )
        by_rate[_d(line.findtext("AliquotaIVA"))] += total
    doc_total = Decimal(0)
    for r in b.iterfind("DatiBeniServizi/DatiRiepilogo"):
        rate = _d(r.findtext("AliquotaIVA"))
        taxable, vat = _d(r.findtext("ImponibileImporto")), _d(r.findtext("Imposta"))
        if taxable != by_rate[rate]:
            errors.append(f"{path.name}: imponibile {taxable} != somma righe {by_rate[rate]}")
        if vat != q2(taxable * rate / 100):
            errors.append(f"{path.name}: imposta {vat} non coerente con aliquota {rate}")
        doc_total += taxable + vat
    declared = _d(dgd.findtext("ImportoTotaleDocumento"))
    if declared != doc_total:
        errors.append(f"{path.name}: totale {declared} != imponibile+imposta {doc_total}")

    tags = anomalies.get(f"{key[0]}:{key[1]}", set())
    details = b.findall("DatiPagamento/DettaglioPagamento")
    if key[0] == "TD01" and not details and "senza_dati_pagamento" not in tags:
        errors.append(f"{path.name}: DatiPagamento mancante senza anomalia dichiarata")
    if details and not tags & INTENTIONAL_PAYMENT_ANOMALIES:
        rate_sum = sum(_d(d.findtext("ImportoPagamento")) for d in details)
        if rate_sum != declared:
            errors.append(f"{path.name}: somma rate {rate_sum} != totale {declared}")
    for d in details:
        iban = d.findtext("IBAN")
        if iban and not is_valid_iban(iban):
            errors.append(f"{path.name}: IBAN non valido {iban}")
    return errors, key


def validate_dataset(out_dir: Path) -> list[str]:
    errors: list[str] = []
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    truth = out_dir / "verita"

    scenarios = _read_csv(truth / "scenari.csv")
    anomalies: dict[str, set[str]] = defaultdict(set)
    for s in scenarios:
        for doc in s["documenti"].split():
            anomalies[doc].add(s["caso"])

    # 1. XML
    xml_files = sorted((out_dir / "fatture").glob("*.xml"))
    doc_keys: set[tuple] = set()
    for path in xml_files:
        errs, key = check_xml(path, anomalies)
        errors += errs
        if key in doc_keys:
            errors.append(f"{path.name}: documento duplicato {key}")
        doc_keys.add(key)

    # 1b. Scadenzario del gestionale: stessi documenti e totali degli XML
    schedule_path = out_dir / "scadenzario_gestionale.csv"
    if schedule_path.exists():
        types = {"FT": "TD01", "NC": "TD04"}
        with schedule_path.open(encoding="latin-1", newline="") as f:
            schedule = {(types[r["TipoDoc"]], r["NumDoc"], r["DataDoc"]) for r in csv.DictReader(f)}
        if schedule != doc_keys:
            errors.append("scadenzario_gestionale.csv: documenti diversi dagli XML")

    # 2. Anagrafica
    for row in _read_csv(out_dir / "anagrafica_clienti.csv", ";"):
        if not is_valid_vat(row["paese"], row["partita_iva"]):
            errors.append(f"anagrafica {row['codice_cliente']}: P.IVA non valida")

    # 3. Estratti conto
    txs: dict[tuple[str, str], Decimal] = {}
    for path in sorted(out_dir.glob("estratto_conto_*.csv")):
        account = path.stem.removeprefix("estratto_conto_")
        for row in _read_csv(path, ";"):
            dare, avere = row["Dare"], row["Avere"]
            if bool(dare) == bool(avere):
                errors.append(f"{path.name} {row['Riferimento banca']}: serve Dare oppure Avere")
            key = (account, row["Riferimento banca"])
            if key in txs:
                errors.append(f"{path.name}: riferimento duplicato {key[1]}")
            txs[key] = _it_amount(avere) - _it_amount(dare)
            iban = row["IBAN controparte"]
            if iban and not is_valid_iban(iban):
                errors.append(f"{path.name} {key[1]}: IBAN controparte non valido")

    # 4. Verità
    movements = _read_csv(truth / "movimenti.csv")
    if {(m["conto"], m["riferimento"]) for m in movements} != set(txs):
        errors.append("verita/movimenti.csv non corrisponde agli estratti conto")
    for m in movements:
        key = (m["conto"], m["riferimento"])
        if key in txs and txs[key] != _d(m["importo"]):
            errors.append(f"verità movimento {key}: importo diverso dall'estratto conto")

    installments: dict[tuple, dict] = {}
    for r in _read_csv(truth / "rate_al_riferimento.csv"):
        installments[(r["fattura_numero"], r["fattura_data"], r["rata"])] = r
        if ("TD01", r["fattura_numero"], r["fattura_data"]) not in doc_keys:
            errors.append(f"rata di fattura inesistente: {r['fattura_numero']}")

    per_tx: dict[tuple, Decimal] = defaultdict(Decimal)
    per_inst: dict[tuple, Decimal] = defaultdict(Decimal)
    for a in _read_csv(truth / "allocazioni.csv"):
        amount = _d(a["importo"])
        if amount <= 0:
            errors.append(f"allocazione con importo non positivo: {a}")
        ikey = (a["fattura_numero"], a["fattura_data"], a["rata"])
        if ikey not in installments:
            errors.append(f"allocazione su rata inesistente {ikey}")
        if a["origine"] == "movimento":
            tkey = (a["conto"], a["riferimento"])
            if tkey not in txs:
                errors.append(f"allocazione su movimento inesistente {tkey}")
            per_tx[tkey] += amount
            if a["stato"] == "annullata" and (a["conto"], a["annullata_da"]) not in txs:
                errors.append(f"annullata da movimento inesistente {a['annullata_da']}")
        if a["stato"] == "confermata":
            per_inst[ikey] += amount
    for tkey, total in per_tx.items():
        if tkey in txs and total > txs[tkey]:
            errors.append(f"movimento {tkey}: allocati {total} oltre l'importo {txs[tkey]}")
    for ikey, r in installments.items():
        amount = _d(r["importo"])
        if per_inst[ikey] > amount:
            errors.append(f"rata {ikey}: allocati {per_inst[ikey]} oltre il dovuto {amount}")
        if amount - per_inst[ikey] != _d(r["residuo"]):
            errors.append(f"rata {ikey}: residuo non coerente con le allocazioni")

    # 5. Copertura dei casi difficili
    minimum = manifest["params"]["hard_case_min"]
    counts = defaultdict(int)
    for s in scenarios:
        counts[s["caso"]] += 1
    for case in HARD_CASES:
        if counts[case] < minimum:
            errors.append(f"caso {case}: {counts[case]} occorrenze, minimo {minimum}")
    return errors


def main(argv: list[str] | None = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1:
        sys.exit("uso: python -m synthetic.validate <cartella del dataset>")
    out_dir = Path(args[0])
    errors = validate_dataset(out_dir)
    n_xml = len(list((out_dir / "fatture").glob("*.xml")))
    if errors:
        print(f"{len(errors)} errori:")
        for e in errors[:50]:
            print(" ", e)
        sys.exit(1)
    print(f"OK: {n_xml} XML validi contro lo schema XSD, verità coerente, casi difficili coperti.")


if __name__ == "__main__":
    main()
