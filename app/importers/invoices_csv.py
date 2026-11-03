"""Scadenzario esportato dal gestionale in tabella: una riga per rata.

Le righe con lo stesso tipo + numero + data formano un documento. Il risultato è lo
stesso formato comune degli XML, salvato con le stesse regole (invoices.store_documents).
"""

from collections import Counter
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.identifiers import normalize_iban, normalize_vat
from app.importers.common import FileRejected, Issue
from app.importers.csv_mapping import CsvError, parse_date, parse_decimal, read_rows, value
from app.importers.documents import ParsedDocument, ParsedInstallment, ParsedParty
from app.importers.invoices import store_documents
from app.models import SourceFile, Tenant
from app.models.enums import IssueSeverity

ERR = IssueSeverity.ERROR


def read_invoices_csv(cfg: TenantConfig, path: Path) -> list[ParsedDocument]:
    fmt = cfg.invoices_csv
    assert fmt is not None
    docs: dict[tuple, ParsedDocument] = {}
    for line, row in read_rows(path, fmt):

        def get(field: str, row: dict[str, str] = row) -> str | None:
            return value(row, fmt, field)

        where = f"riga {line}"
        raw_type = get("document_type")
        doc_type = cfg.invoice_document_types.get(raw_type or "", raw_type)
        if not doc_type or not doc_type.startswith("TD"):
            raise CsvError(f"{where}: tipo documento {raw_type!r} non mappato")
        number, issue_date = get("number"), parse_date(get("issue_date"), fmt)
        if not number or not issue_date:
            raise CsvError(f"{where}: numero o data documento mancante")
        key = (doc_type, number, issue_date)
        total = parse_decimal(get("total"), fmt)

        doc = docs.get(key)
        if doc is None:
            vat = normalize_vat(get("customer_vat_country"), get("customer_vat_number"))
            name = get("customer_name")
            if not name:
                raise CsvError(f"{where}: ragione sociale del cliente mancante")
            doc = ParsedDocument(
                source_ref=where,
                supplier_vat=(cfg.vat_country, cfg.vat_number),
                customer=ParsedParty(
                    legal_name=name,
                    vat_country=vat[0],
                    vat_number=vat[1],
                    erp_code=get("customer_erp_code"),
                ),
                document_type=doc_type,
                number=number,
                issue_date=issue_date,
                currency="EUR",
                total=total,
                related_number=get("related_number"),
                related_date=parse_date(get("related_date"), fmt),
                has_payment_data=False,
            )
            docs[key] = doc
        elif doc.total != total:
            raise CsvError(f"{where}: totale diverso dalle altre righe dello stesso documento")

        seq = get("installment_seq")
        if seq:
            raw_method = get("payment_method")
            doc.has_payment_data = True
            doc.installments.append(
                ParsedInstallment(
                    seq=int(seq),
                    due_date=parse_date(get("due_date"), fmt),
                    amount=parse_decimal(get("installment_amount"), fmt),
                    payment_method=cfg.invoice_payment_methods.get(raw_method or "", raw_method),
                    iban=normalize_iban(get("iban")),
                )
            )
    for doc in docs.values():
        doc.installments.sort(key=lambda i: i.seq)
    return list(docs.values())


def handle_invoices_csv(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    path: Path,
    data: bytes,
    source: SourceFile,
) -> tuple[Counter, list[Issue]]:
    if cfg.invoices_csv is None:
        raise FileRejected(
            Issue(ERR, "configurazione_mancante", "imports.invoices_csv non configurato")
        )
    try:
        docs = read_invoices_csv(cfg, path)
    except CsvError as exc:
        raise FileRejected(Issue(ERR, "csv_non_leggibile", str(exc))) from exc
    return store_documents(session, cfg, tenant, docs, source)
