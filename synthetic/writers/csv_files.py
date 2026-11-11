"""Estratto conto, anagrafica clienti e scadenzario del gestionale in CSV.

Colonne, separatori, formato di date e importi e codifica sono quelli dichiarati dall'azienda
in `imports` (vedi synthetic/formats.py): i file escono come li esporterebbero la sua banca e
il suo gestionale, e l'importazione li rilegge con la stessa configurazione.
"""

import csv
from pathlib import Path

from synthetic.formats import CsvSpec, require
from synthetic.model import BankTx, Customer, Document

BANK_ORDER = (
    "booking_date",
    "value_date",
    "debit",
    "credit",
    "amount",
    "currency",
    "operation",
    "description",
    "payer_name",
    "payer_iban",
    "bank_reference",
)

# Anagrafica: campi mappati dall'azienda più alcune colonne che un gestionale esporta comunque
# e che l'importazione ignora (posizione fissa dopo il codice di pagamento).
CUSTOMER_ORDER_HEAD = (
    "erp_code",
    "legal_name",
    "vat_country",
    "vat_number",
    "tax_code",
    "street",
    "postal_code",
    "city",
    "province",
    "country",
    "erp_payment_code",
)
CUSTOMER_EXTRA = ("descrizione_pagamento", "banca_appoggio", "abi", "cab")
CUSTOMER_ORDER_TAIL = ("recipient_code", "pec")
CONTACT_ROLES = {"administration": "amministrazione", "sales": "commerciale"}

SCHEDULE_ORDER = (
    "document_type",
    "number",
    "issue_date",
    "customer_erp_code",
    "customer_vat_country",
    "customer_vat_number",
    "customer_name",
    "total",
    "installment_seq",
    "due_date",
    "installment_amount",
    "payment_method",
    "iban",
    "related_number",
    "related_date",
)


def _open(path: Path, spec: CsvSpec):
    f = path.open("w", newline="", encoding=spec.encoding)
    return f, csv.writer(f, delimiter=spec.delimiter, lineterminator="\n")


def _row(spec: CsvSpec, order: tuple[str, ...], values: dict[str, str]) -> list[str]:
    """Valori nell'ordine delle intestazioni; due campi sulla stessa colonna contano una volta."""
    seen: dict[str, str] = {}
    for key in order:
        if key in spec.columns:
            seen.setdefault(spec.columns[key], values.get(key, ""))
    return list(seen.values())


def write_bank_statement(path: Path, spec: CsvSpec, txs: list[BankTx]) -> None:
    """Un file per conto. Importo in due colonne (Dare/Avere) oppure in una sola con il segno."""
    require(spec, "bank_statement_csv", "booking_date", "description", "operation",
            "payer_name", "payer_iban", "bank_reference")  # fmt: skip
    signed = "amount" in spec.columns
    if not signed:
        require(spec, "bank_statement_csv", "debit", "credit")
    order = tuple(
        k for k in BANK_ORDER if (k == "amount") == signed or k not in ("amount", "debit", "credit")
    )
    f, w = _open(path, spec)
    with f:
        w.writerow(spec.header(order))
        for tx in txs:
            values = {
                "booking_date": spec.date(tx.booking_date),
                "value_date": spec.date(tx.value_date),
                "debit": spec.amount(-tx.amount) if tx.amount < 0 else "",
                "credit": spec.amount(tx.amount) if tx.amount > 0 else "",
                "amount": spec.amount(tx.amount),
                "currency": "EUR",
                "operation": tx.description,
                "description": tx.remittance,
                "payer_name": tx.counterparty,
                "payer_iban": tx.counterparty_iban or "",
                "bank_reference": tx.ref,
            }
            w.writerow(_row(spec, order, values))


def write_customers(path: Path, spec: CsvSpec, customers: list[Customer]) -> None:
    require(spec, "customers_csv", "erp_code", "legal_name", "vat_country", "vat_number",
            "erp_payment_code")  # fmt: skip
    contact_columns = [
        (CONTACT_ROLES.get(m.get("role")), field, m[field])
        for m in spec.raw.get("contacts") or []
        for field in ("name", "email", "phone")
        if m.get(field)
    ]
    header = (
        spec.header(CUSTOMER_ORDER_HEAD)
        + list(CUSTOMER_EXTRA)
        + spec.header(CUSTOMER_ORDER_TAIL)
        + [column for _, _, column in contact_columns]
    )
    f, w = _open(path, spec)
    with f:
        w.writerow(header)
        for c in customers:
            a = c.address
            values = {
                "erp_code": c.code,
                "legal_name": c.legal_name,
                "vat_country": c.country,
                "vat_number": c.vat_number,
                "tax_code": c.tax_code or "",
                "street": f"{a.street} {a.number}" if a.number else a.street,
                "postal_code": a.postal_code,
                "city": a.city,
                "province": a.province or "",
                "country": a.country,
                "erp_payment_code": c.erp_payment_code,
                "recipient_code": c.recipient_code,
                "pec": c.pec or "",
            }
            contacts = []
            for role, field, _ in contact_columns:
                contact = next((ct for ct in c.contacts if ct.role == role), None)
                contacts.append((getattr(contact, field) or "") if contact else "")
            w.writerow(
                _row(spec, CUSTOMER_ORDER_HEAD, values)
                + [c.erp_payment_desc, c.bank, c.abi, c.cab]
                + _row(spec, CUSTOMER_ORDER_TAIL, values)
                + contacts
            )


def write_erp_schedule(path: Path, spec: CsvSpec, tenant: dict, documents: list[Document]) -> None:
    """Scadenzario come lo esporta il gestionale: una riga per rata (una per nota di credito).

    Contiene le stesse informazioni degli XML (anche le stesse anomalie), così importare
    l'uno o l'altro deve dare lo stesso risultato.
    """
    require(spec, "invoices_csv", "document_type", "number", "issue_date", "customer_erp_code",
            "customer_vat_number", "customer_name", "total", "installment_seq", "due_date",
            "installment_amount", "payment_method", "related_number", "related_date")  # fmt: skip
    doc_codes = {v: k for k, v in (spec.raw.get("document_types") or {}).items()}
    method_codes = {v: k for k, v in (spec.raw.get("payment_methods") or {}).items()}
    ibans = {a["key"]: a["iban"] for a in tenant["bank_accounts"]}
    f, w = _open(path, spec)
    with f:
        w.writerow(spec.header(SCHEDULE_ORDER))
        for doc in sorted(documents, key=lambda d: (d.issue_date, d.doc_type, d.number)):
            c = doc.customer
            values = {
                "document_type": doc_codes.get(doc.doc_type, doc.doc_type),
                "number": doc.number,
                "issue_date": spec.date(doc.issue_date),
                "customer_erp_code": c.code,
                "customer_vat_country": c.country,
                "customer_vat_number": c.vat_number,
                "customer_name": c.legal_name,
                "total": spec.amount(doc.total),
                "related_number": doc.related.number if doc.related else "",
                "related_date": spec.date(doc.related.issue_date) if doc.related else "",
            }
            if doc.is_credit_note or not doc.with_payment_data:
                w.writerow(_row(spec, SCHEDULE_ORDER, values))
                continue
            riba = c.method == "MP12"
            for inst in doc.installments:
                rate = {
                    "installment_seq": str(inst.seq),
                    "due_date": spec.date(inst.xml_due_date),
                    "installment_amount": spec.amount(inst.xml_amount),
                    "payment_method": method_codes.get(c.method, c.method),
                    "iban": "" if riba else ibans[c.company_account],
                }
                w.writerow(_row(spec, SCHEDULE_ORDER, values | rate))
