"""Validazione di un dataset generato, rileggendo i file (non gli oggetti del generatore).

    uv run python -m synthetic.validate data/synthetic/seed-42

Controlla: XSD FatturaPA, coerenza aritmetica dei documenti, cifre di controllo di P.IVA e
IBAN, coerenza del file di verità con estratti conto e fatture, copertura dei casi difficili.
I CSV si leggono con i formati dichiarati dall'azienda del dataset (manifest: params.tenant).
"""

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from lxml import etree

from app.importers.fatturapa_schema import validation_errors
from synthetic import formats
from synthetic.ids import is_valid_iban, is_valid_vat
from synthetic.params import HARD_CASES
from synthetic.util import q2

# Anomalie volute: per questi documenti la somma delle rate può non tornare.
INTENTIONAL_PAYMENT_ANOMALIES = {"senza_dati_pagamento", "rate_non_quadrano"}


def _d(text: str) -> Decimal:
    return Decimal(text)


def _read_csv(path: Path, delimiter: str = ",", encoding: str = "utf-8") -> list[dict[str, str]]:
    with path.open(encoding=encoding, newline="") as f:
        return list(csv.DictReader(f, delimiter=delimiter))


def _read_spec(path: Path, spec: formats.CsvSpec) -> list[dict[str, str]]:
    """Righe del CSV con i nomi logici dei campi al posto delle colonne dell'azienda."""
    rows = _read_csv(path, spec.delimiter, spec.encoding)
    return [{k: row.get(col, "") for k, col in spec.columns.items()} for row in rows]


def _iso(text: str, spec: formats.CsvSpec) -> str:
    return datetime.strptime(text, spec.date_format).date().isoformat()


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


CAMT_XSD = Path(__file__).resolve().parents[1] / "app/importers/schemas/camt053/camt.053.001.02.xsd"


def check_camt053(path: Path, account: str, txs: dict[tuple[str, str], Decimal]) -> list[str]:
    """Estratti camt.053 riletti in modo indipendente dal lettore dell'applicazione: schema
    ufficiale, quadratura di ogni giorno, continuità tra un giorno e l'altro, riferimenti."""
    errors: list[str] = []
    parser = etree.XMLParser(no_network=True, resolve_entities=False, load_dtd=False,
                             huge_tree=True)  # fmt: skip
    doc = etree.parse(str(path), parser)
    schema = etree.XMLSchema(etree.parse(str(CAMT_XSD)))
    if not schema.validate(doc):
        errors.append(f"{path.name}: non valido contro lo schema ({schema.error_log.last_error})")
    ns = {"c": doc.getroot().nsmap[None]}

    def signed(el) -> Decimal:
        value = _d(el.findtext("c:Amt", namespaces=ns))
        return value if el.findtext("c:CdtDbtInd", namespaces=ns) == "CRDT" else -value

    previous = None
    for stmt in doc.getroot().iterfind("c:BkToCstmrStmt/c:Stmt", ns):
        bal = {b.findtext("c:Tp/c:CdOrPrtry/c:Cd", namespaces=ns): signed(b)
               for b in stmt.iterfind("c:Bal", ns)}  # fmt: skip
        moved = Decimal("0")
        for ntry in stmt.iterfind("c:Ntry", ns):
            amount = signed(ntry)
            moved += amount
            parts = [
                (t.findtext("c:Refs/c:AcctSvcrRef", namespaces=ns),
                 t.findtext("c:AmtDtls/c:TxAmt/c:Amt", namespaces=ns))
                for t in ntry.iterfind("c:NtryDtls/c:TxDtls", ns)
            ]  # fmt: skip
            split = len(parts) >= 2 and all(a for _, a in parts)
            if split and sum(_d(a) for _, a in parts) != abs(amount):
                errors.append(f"{path.name}: distinta che non somma")
            sign = 1 if amount > 0 else -1
            for ref, part in (parts if split else [(ntry.findtext("c:AcctSvcrRef", namespaces=ns),
                                                    None)]):  # fmt: skip
                key = (account, ref)
                if key in txs:
                    errors.append(f"{path.name}: riferimento duplicato {key[1]}")
                txs[key] = sign * _d(part) if part else amount
            iban = ntry.findtext(".//c:RltdPties//c:IBAN", namespaces=ns)
            if iban and not is_valid_iban(iban):
                errors.append(f"{path.name} {key[1]}: IBAN controparte non valido")
        day = stmt.findtext("c:Id", namespaces=ns)
        if bal["OPBD"] + moved != bal["CLBD"]:
            errors.append(f"{path.name} {day}: i saldi non quadrano")
        if previous is not None and previous != bal["OPBD"]:
            errors.append(f"{path.name} {day}: il saldo iniziale non continua il precedente")
        previous = bal["CLBD"]
    return errors


def validate_dataset(out_dir: Path) -> list[str]:  # noqa: C901  # controllo dei dati sintetici
    from synthetic.generate import load_tenant

    errors: list[str] = []
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    tenant = load_tenant(manifest["params"].get("tenant", "lorvani"))
    sources = formats.sources(tenant)
    truth = out_dir / "verita"

    scenarios = _read_csv(truth / "scenari.csv")
    anomalies: dict[str, set[str]] = defaultdict(set)
    for s in scenarios:
        for doc in s["documenti"].split():
            anomalies[doc].add(s["caso"])

    # 1. XML (se l'azienda li fornisce)
    doc_keys: set[tuple] = set()
    xml_keys: set[tuple] | None = None
    if "fatturapa" in sources:
        xml_keys = set()
        for path in sorted((out_dir / formats.invoice_folder(tenant)).glob("*.xml")):
            errs, key = check_xml(path, anomalies)
            errors += errs
            if key in xml_keys:
                errors.append(f"{path.name}: documento duplicato {key}")
            xml_keys.add(key)
        doc_keys = xml_keys

    # 1b. Scadenzario del gestionale: stessi documenti degli XML; rate che sommano al totale
    spec = formats.csv_spec(tenant, "invoices_csv")
    if spec and "invoices_csv" in sources:
        types = spec.raw.get("document_types") or {}
        totals: dict[tuple, Decimal] = {}
        rates: dict[tuple, Decimal] = defaultdict(Decimal)
        for r in _read_spec(out_dir / spec.file, spec):
            doc_type = types.get(r["document_type"], r["document_type"])
            key = (doc_type, r["number"], _iso(r["issue_date"], spec))
            totals[key] = spec.parse_amount(r["total"])
            if r.get("installment_amount"):
                rates[key] += spec.parse_amount(r["installment_amount"])
        for key, total in rates.items():
            tags = anomalies.get(f"{key[0]}:{key[1]}", set())
            if total != totals[key] and not tags & INTENTIONAL_PAYMENT_ANOMALIES:
                errors.append(f"{spec.file}: rate di {key[1]} {total} != totale {totals[key]}")
        if xml_keys is not None and set(totals) != xml_keys:
            errors.append(f"{spec.file}: documenti diversi dagli XML")
        doc_keys = doc_keys or set(totals)

    # 2. Anagrafica
    spec = formats.csv_spec(tenant, "customers_csv")
    for row in _read_spec(out_dir / spec.file, spec):
        if not is_valid_vat(row["vat_country"], row["vat_number"]):
            errors.append(f"anagrafica {row['erp_code']}: P.IVA non valida")

    # 3. Estratti conto
    spec = formats.csv_spec(tenant, "bank_statement_csv", "")
    signed = "amount" in spec.columns
    txs: dict[tuple[str, str], Decimal] = {}
    for account in (a["key"] for a in tenant["bank_accounts"]):
        path = out_dir / formats.statement_file(tenant, account)
        if path.with_suffix(".xml").exists():  # dataset con gli estratti in camt.053
            errors += check_camt053(path.with_suffix(".xml"), account, txs)
            continue
        for row in _read_spec(path, spec):
            ref = row["bank_reference"]
            if signed:
                amount = spec.parse_amount(row["amount"])
                if not amount:
                    errors.append(f"{path.name} {ref}: importo mancante o zero")
            else:
                dare, avere = row["debit"], row["credit"]
                if bool(dare) == bool(avere):
                    errors.append(f"{path.name} {ref}: serve Dare oppure Avere")
                amount = spec.parse_amount(avere) - spec.parse_amount(dare)
            key = (account, ref)
            if key in txs:
                errors.append(f"{path.name}: riferimento duplicato {key[1]}")
            txs[key] = amount
            iban = row["payer_iban"]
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
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    n_xml = sum(1 for name in manifest["files"] if name.endswith(".xml"))
    if errors:
        print(f"{len(errors)} errori:")
        for e in errors[:50]:
            print(" ", e)
        sys.exit(1)
    documents = manifest["counts"]["fatture"] + manifest["counts"]["note_credito"]
    what = (
        f"{n_xml} XML validi contro lo schema XSD"
        if n_xml
        else f"{documents} documenti nello scadenzario del gestionale (nessun XML)"
    )
    print(f"OK: {what}, verità coerente, casi difficili coperti.")


if __name__ == "__main__":
    main()
