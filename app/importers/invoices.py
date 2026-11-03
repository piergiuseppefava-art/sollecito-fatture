"""Salvataggio dei documenti letti (da XML o CSV): fatture, note di credito, rate.

Regole sulle rate (concordate in Fase 3):
- XML senza DatiPagamento, o rate che non sommano al totale: una rata unica pari al
  totale, senza scadenza (la calcolerà lo scadenzario dai termini del cliente);
- scadenza non plausibile (prima della data fattura o oltre N giorni): rata con
  l'importo dell'XML ma senza scadenza.
Così non si sollecita mai un importo o una data presi da dati inaffidabili.
"""

from collections import Counter
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.importers.common import FileRejected, Issue
from app.importers.customers import find_or_create_customer
from app.importers.documents import RECEIVABLE_TYPES, ParsedDocument, ParsedInstallment
from app.importers.fatturapa import FatturaPAError, read_fatturapa
from app.importers.p7m import P7mError, unwrap_p7m
from app.models import Installment, Invoice, SourceFile, Tenant
from app.models.enums import CREDIT_NOTE_TYPES, DueDateSource, IssueSeverity

WARN, ERR, INFO = IssueSeverity.WARNING, IssueSeverity.ERROR, IssueSeverity.INFO


def document_total(doc: ParsedDocument) -> tuple[Decimal | None, list[Issue]]:
    issues = []
    total = doc.total
    if total is None and doc.summary_total is not None:
        total = doc.summary_total
        issues.append(
            Issue(
                INFO,
                "totale_da_riepilogo",
                "ImportoTotaleDocumento assente: totale calcolato da DatiRiepilogo",
                details={"totale": str(total)},
            )
        )
    elif total is not None and doc.summary_total is not None and total != doc.summary_total:
        issues.append(
            Issue(
                WARN,
                "totale_non_coerente",
                "il totale non corrisponde a imponibile + imposta",
                details={"totale": str(total), "riepilogo": str(doc.summary_total)},
            )
        )
    return total, issues


def plan_installments(
    doc: ParsedDocument, total: Decimal, max_days: int
) -> tuple[list[ParsedInstallment], list[Issue]]:
    """Rate da salvare (scadenza None = da calcolare) e anomalie trovate."""
    if doc.is_credit_note:
        return [], []
    first = doc.installments[0] if doc.installments else None

    def single(code: str, message: str, details: dict) -> tuple[list, list]:
        inst = ParsedInstallment(
            1, None, total, first.payment_method if first else None, first.iban if first else None
        )
        return [inst], [Issue(WARN, code, message, details=details)]

    if not doc.has_payment_data or not doc.installments:
        return single(
            "senza_dati_pagamento",
            "nessun dato di pagamento: rata unica pari al "
            "totale, scadenza da calcolare dai termini",
            {},
        )
    amounts = [i.amount for i in doc.installments]
    if any(a is None or a <= 0 for a in amounts) or sum(a or 0 for a in amounts) != total:
        return single(
            "rate_non_quadrano",
            "la somma delle rate non è uguale al totale: rata "
            "unica pari al totale, scadenza da calcolare",
            {"somma_rate": str(sum(a or 0 for a in amounts)), "totale": str(total)},
        )

    issues = []
    out = []
    latest = doc.issue_date + timedelta(days=max_days)
    for inst in doc.installments:
        due = inst.due_date
        if due is None:
            issues.append(
                Issue(
                    WARN,
                    "scadenza_mancante",
                    f"rata {inst.seq} senza scadenza",
                    details={"rata": inst.seq},
                )
            )
        elif not doc.issue_date <= due <= latest:
            issues.append(
                Issue(
                    WARN,
                    "scadenza_non_plausibile",
                    f"rata {inst.seq}: scadenza {due.isoformat()} scartata",
                    details={"rata": inst.seq, "scadenza_xml": due.isoformat()},
                )
            )
            due = None
        out.append(ParsedInstallment(inst.seq, due, inst.amount, inst.payment_method, inst.iban))
    return out, issues


def _same_document(
    existing: Invoice, customer_id: int, total: Decimal, installments: list[ParsedInstallment]
) -> bool:
    return (
        existing.customer_id == customer_id
        and existing.total_amount == total
        and [(i.amount, i.due_date) for i in existing.installments]
        == [(i.amount, i.due_date) for i in installments]
    )


def store_documents(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    docs: list[ParsedDocument],
    source: SourceFile,
) -> tuple[Counter, list[Issue]]:
    counts: Counter = Counter()
    issues: list[Issue] = []
    for doc in docs:
        doc_issues: list[Issue] = []
        if doc.document_type not in RECEIVABLE_TYPES | CREDIT_NOTE_TYPES:
            issues.append(
                Issue(
                    INFO,
                    "tipo_documento_ignorato",
                    f"{doc.document_type} {doc.number}: non è un credito verso il cliente",
                    source_ref=doc.source_ref,
                )
            )
            counts["ignorati"] += 1
            continue

        customer, created, cust_issues = find_or_create_customer(
            session, tenant, doc.customer, source, doc.source_ref
        )
        issues += cust_issues
        counts["clienti creati"] += created

        total, total_issues = document_total(doc)
        doc_issues += total_issues
        if total is None:
            raise FileRejected(
                Issue(
                    ERR,
                    "totale_mancante",
                    f"{doc.number}: né ImportoTotaleDocumento né DatiRiepilogo",
                )
            )
        positive = total > 0 or doc.is_credit_note
        if not positive:
            doc_issues.append(
                Issue(
                    ERR,
                    "totale_non_positivo",
                    f"{doc.document_type} con totale {total}: nessuna rata creata",
                )
            )
            installments = []
        else:
            installments, inst_issues = plan_installments(doc, total, cfg.due_date_max_days)
            doc_issues += inst_issues

        existing = session.scalar(
            select(Invoice).where(
                Invoice.tenant_id == tenant.id,
                Invoice.document_type == doc.document_type,
                Invoice.number == doc.number,
                Invoice.issue_date == doc.issue_date,
            )
        )
        if existing is not None:
            if _same_document(existing, customer.id, total, installments):
                counts["documenti già presenti"] += 1
            else:
                counts["documenti già presenti con dati diversi"] += 1
                issues.append(
                    Issue(
                        WARN,
                        "documento_diverso",
                        f"{doc.number} del "
                        f"{doc.issue_date.isoformat()} già presente con dati diversi: non "
                        "sovrascritto",
                        source_ref=doc.source_ref,
                        entity_type="invoice",
                        entity_id=existing.id,
                        customer_id=customer.id,
                    )
                )
            continue

        invoice = Invoice(
            tenant_id=tenant.id,
            customer_id=customer.id,
            document_type=doc.document_type,
            number=doc.number,
            issue_date=doc.issue_date,
            total_amount=total,
            currency=doc.currency,
            related_document_number=doc.related_number,
            related_document_date=doc.related_date,
            source_file_id=source.id,
            source_ref=doc.source_ref,
        )
        invoice.installments = [
            Installment(
                tenant_id=tenant.id,
                seq=i.seq,
                due_date=i.due_date,
                due_date_source=DueDateSource.XML if i.due_date else None,
                amount=i.amount,
                payment_method=i.payment_method,
                iban=i.iban,
                source_file_id=source.id,
                source_ref=doc.source_ref,
            )
            for i in installments
        ]
        session.add(invoice)
        session.flush()
        if doc.is_credit_note:
            counts["note di credito"] += 1
            link_credit_note(session, invoice)
        else:
            counts["fatture"] += 1
            counts["rate"] += len(installments)
        for issue in doc_issues:
            issue.source_ref = issue.source_ref or doc.source_ref
            issue.entity_type, issue.entity_id = "invoice", invoice.id
            issue.customer_id = customer.id
            issue.details = {"documento": f"{doc.document_type}:{doc.number}"} | issue.details
        issues += doc_issues
    return counts, issues


def link_credit_note(session: Session, note: Invoice) -> bool:
    """Collega la nota di credito alla fattura rettificata dello stesso cliente, se è una sola."""
    if note.related_invoice_id or not note.related_document_number:
        return bool(note.related_invoice_id)
    query = select(Invoice.id).where(
        Invoice.tenant_id == note.tenant_id,
        Invoice.customer_id == note.customer_id,  # una nota non rettifica fatture di altri
        Invoice.number == note.related_document_number,
        Invoice.document_type.not_in(CREDIT_NOTE_TYPES),
        Invoice.id != note.id,
    )
    if note.related_document_date:
        query = query.where(Invoice.issue_date == note.related_document_date)
    ids = session.scalars(query.limit(2)).all()
    if len(ids) != 1:
        return False
    note.related_invoice_id = ids[0]
    return True


def link_pending_credit_notes(session: Session, tenant: Tenant) -> int:
    """Seconda passata: collega le note di credito importate prima della fattura."""
    notes = session.scalars(
        select(Invoice).where(
            Invoice.tenant_id == tenant.id,
            Invoice.document_type.in_(CREDIT_NOTE_TYPES),
            Invoice.related_invoice_id.is_(None),
            Invoice.related_document_number.is_not(None),
        )
    ).all()
    linked = sum(link_credit_note(session, n) for n in notes)
    session.flush()
    return linked


def handle_fatturapa(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    path: Path,
    data: bytes,
    source: SourceFile,
) -> tuple[Counter, list[Issue]]:
    issues: list[Issue] = []
    if path.suffix.lower() == ".p7m":
        try:
            data = unwrap_p7m(data)
        except P7mError as exc:
            raise FileRejected(Issue(ERR, "p7m_non_leggibile", str(exc))) from exc
    try:
        docs, xsd_errors = read_fatturapa(data)
    except FatturaPAError as exc:
        raise FileRejected(Issue(ERR, "xml_non_leggibile", str(exc))) from exc
    if xsd_errors:
        issues.append(
            Issue(
                WARN,
                "xsd_non_valido",
                "il file non rispetta lo schema XSD: importato comunque",
                details={"errori": xsd_errors[:5]},
            )
        )
    for doc in docs:
        if doc.supplier_vat != (cfg.vat_country, cfg.vat_number):
            raise FileRejected(
                Issue(
                    ERR,
                    "emittente_diverso",
                    f"il documento non è emesso dall'azienda {cfg.slug}: "
                    f"emittente {doc.supplier_vat[0]}{doc.supplier_vat[1]}",
                    details={"numero": doc.number},
                )
            )
    counts, doc_issues = store_documents(session, cfg, tenant, docs, source)
    return counts, issues + doc_issues
