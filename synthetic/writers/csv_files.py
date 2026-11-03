"""Estratto conto (formato home banking italiano) e anagrafica clienti in CSV."""

import csv
from pathlib import Path

from synthetic.model import BankTx, Customer
from synthetic.util import it_amount, it_date

BANK_COLUMNS = [
    "Data contabile",
    "Data valuta",
    "Dare",
    "Avere",
    "Divisa",
    "Descrizione operazione",
    "Causale",
    "Ordinante/Beneficiario",
    "IBAN controparte",
    "Riferimento banca",
]

CUSTOMER_COLUMNS = [
    "codice_cliente",
    "ragione_sociale",
    "paese",
    "partita_iva",
    "codice_fiscale",
    "indirizzo",
    "cap",
    "comune",
    "provincia",
    "cod_pagamento",
    "descrizione_pagamento",
    "banca_appoggio",
    "abi",
    "cab",
    "codice_destinatario",
    "pec",
    "referente_amministrativo",
    "email_amministrazione",
    "telefono_amministrazione",
    "email_commerciale",
]


def write_bank_statement(path: Path, txs: list[BankTx]) -> None:
    """Un file per conto: separatore ';', importi '1.234,56', date gg/mm/aaaa."""
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\n")
        w.writerow(BANK_COLUMNS)
        for tx in txs:
            w.writerow(
                [
                    it_date(tx.booking_date),
                    it_date(tx.value_date),
                    it_amount(-tx.amount) if tx.amount < 0 else "",
                    it_amount(tx.amount) if tx.amount > 0 else "",
                    "EUR",
                    tx.description,
                    tx.remittance,
                    tx.counterparty,
                    tx.counterparty_iban or "",
                    tx.ref,
                ]
            )


def write_customers(path: Path, customers: list[Customer]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\n")
        w.writerow(CUSTOMER_COLUMNS)
        for c in customers:
            admin = next((ct for ct in c.contacts if ct.role == "amministrazione"), None)
            sales = next((ct for ct in c.contacts if ct.role == "commerciale"), None)
            a = c.address
            w.writerow(
                [
                    c.code,
                    c.legal_name,
                    c.country,
                    c.vat_number,
                    c.tax_code or "",
                    f"{a.street} {a.number}" if a.number else a.street,
                    a.postal_code,
                    a.city,
                    a.province or "",
                    c.erp_payment_code,
                    c.erp_payment_desc,
                    c.bank,
                    c.abi,
                    c.cab,
                    c.recipient_code,
                    c.pec or "",
                    (admin.name or "") if admin else "",
                    (admin.email or "") if admin else "",
                    (admin.phone or "") if admin else "",
                    (sales.email or "") if sales else "",
                ]
            )
