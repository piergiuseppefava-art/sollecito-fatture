"""Estratto conto (formato home banking italiano) e anagrafica clienti in CSV."""

import csv
from pathlib import Path

from synthetic.model import BankTx, Customer, Document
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


ERP_SCHEDULE_COLUMNS = [
    "TipoDoc",
    "NumDoc",
    "DataDoc",
    "CodCliente",
    "Paese",
    "PartitaIVA",
    "RagioneSociale",
    "TotaleDoc",
    "NumRata",
    "Scadenza",
    "ImportoRata",
    "ModPag",
    "IBAN",
    "RifDocNumero",
    "RifDocData",
]


def write_erp_schedule(path: Path, tenant: dict, documents: list[Document]) -> None:
    """Scadenzario come lo esporterebbe un gestionale: una riga per rata (una per nota di
    credito), virgola come separatore, punto decimale, date ISO, codifica latin-1.

    Contiene le stesse informazioni degli XML (anche le stesse anomalie), così importare
    l'uno o l'altro deve dare lo stesso risultato.
    """
    ibans = {a["key"]: a["iban"] for a in tenant["bank_accounts"]}
    with path.open("w", newline="", encoding="latin-1") as f:
        w = csv.writer(f, delimiter=",", lineterminator="\n")
        w.writerow(ERP_SCHEDULE_COLUMNS)
        for doc in sorted(documents, key=lambda d: (d.issue_date, d.doc_type, d.number)):
            c = doc.customer
            head = [
                "NC" if doc.is_credit_note else "FT",
                doc.number,
                doc.issue_date.isoformat(),
                c.code,
                c.country,
                c.vat_number,
                c.legal_name,
                f"{doc.total:.2f}",
            ]
            related = (
                [doc.related.number, doc.related.issue_date.isoformat()]
                if doc.related
                else ["", ""]
            )
            if doc.is_credit_note or not doc.with_payment_data:
                w.writerow(head + ["", "", "", "", ""] + related)
                continue
            riba = c.method == "MP12"
            for inst in doc.installments:
                w.writerow(
                    head
                    + [
                        inst.seq,
                        inst.xml_due_date.isoformat(),
                        f"{inst.xml_amount:.2f}",
                        "RB" if riba else "BB",
                        "" if riba else ibans[c.company_account],
                    ]
                    + related
                )
