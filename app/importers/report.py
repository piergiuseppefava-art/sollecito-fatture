"""Report delle anomalie: quelle registrate all'importazione più i controlli sui dati attuali.

Controlli calcolati (si aggiornano da soli quando i dati vengono corretti):
- cliente senza email amministrativa (o senza alcun referente);
- cliente creato dai documenti ma assente dall'anagrafica;
- codice di pagamento del gestionale non tradotto in termini nella configurazione;
- nota di credito non collegata alla fattura rettificata.
"""

import csv
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import Contact, Customer, ImportIssue, Installment, Invoice, SourceFile, Tenant
from app.models.enums import CREDIT_NOTE_TYPES, ContactRole, IssueSeverity

SEVERITY_ORDER = {IssueSeverity.ERROR: 0, IssueSeverity.WARNING: 1, IssueSeverity.INFO: 2}


@dataclass(frozen=True)
class ReportLine:
    severity: str
    code: str
    message: str
    customer_code: str = ""
    customer_name: str = ""
    document: str = ""
    source_file: str = ""
    source_ref: str = ""


def build_report(session: Session, cfg: TenantConfig, tenant: Tenant) -> list[ReportLine]:
    lines: list[ReportLine] = []
    t = tenant.id

    # 1. Anomalie registrate durante l'importazione (non ancora risolte).
    rows = session.execute(
        select(ImportIssue, Customer, SourceFile.filename)
        .outerjoin(Customer, (Customer.tenant_id == t) & (Customer.id == ImportIssue.customer_id))
        .outerjoin(
            SourceFile, (SourceFile.tenant_id == t) & (SourceFile.id == ImportIssue.source_file_id)
        )
        .where(ImportIssue.tenant_id == t, ImportIssue.resolved_at.is_(None))
    )
    for issue, customer, filename in rows:
        lines.append(
            ReportLine(
                severity=issue.severity,
                code=issue.code,
                message=issue.message,
                customer_code=(customer.erp_code or "") if customer else "",
                customer_name=customer.legal_name if customer else "",
                document=issue.details.get("documento", ""),
                source_file=filename or issue.details.get("file", ""),
                source_ref=issue.source_ref or "",
            )
        )

    # 2. Controlli sui dati attuali.
    admin_email = exists().where(
        Contact.tenant_id == t,
        Contact.customer_id == Customer.id,
        Contact.role == ContactRole.ADMINISTRATION,
        Contact.active.is_(True),
        Contact.email.is_not(None),
    )
    any_contact = exists().where(
        Contact.tenant_id == t, Contact.customer_id == Customer.id, Contact.active.is_(True)
    )
    for c, has_contacts in session.execute(
        select(Customer, any_contact).where(Customer.tenant_id == t, ~admin_email)
    ):
        detail = "nessun referente" if not has_contacts else "referenti senza email amministrativa"
        lines.append(
            _customer_line(
                IssueSeverity.WARNING,
                "cliente_senza_email_amministrativa",
                f"{detail}: chiedere un contatto all'azienda",
                c,
            )
        )

    for c in session.scalars(
        select(Customer).where(Customer.tenant_id == t, Customer.erp_code.is_(None))
    ):
        lines.append(
            _customer_line(
                IssueSeverity.INFO,
                "cliente_non_in_anagrafica",
                "creato dalle fatture, assente dall'anagrafica",
                c,
            )
        )

    for c in session.scalars(
        select(Customer).where(Customer.tenant_id == t, Customer.erp_payment_code.is_not(None))
    ):
        if c.erp_payment_code not in cfg.payment_terms:
            lines.append(
                _customer_line(
                    IssueSeverity.WARNING,
                    "codice_pagamento_non_mappato",
                    f"codice {c.erp_payment_code} assente da payment_terms nella configurazione",
                    c,
                )
            )

    for note, c in session.execute(
        select(Invoice, Customer)
        .join(Customer, (Customer.tenant_id == t) & (Customer.id == Invoice.customer_id))
        .where(
            Invoice.tenant_id == t,
            Invoice.document_type.in_(CREDIT_NOTE_TYPES),
            Invoice.related_invoice_id.is_(None),
        )
    ):
        ref = note.related_document_number or "nessun riferimento"
        lines.append(
            ReportLine(
                IssueSeverity.WARNING,
                "nota_credito_non_collegata",
                f"fattura rettificata non trovata ({ref})",
                c.erp_code or "",
                c.legal_name,
                f"{note.document_type}:{note.number}",
            )
        )

    lines.sort(key=lambda r: (SEVERITY_ORDER[r.severity], r.code, r.customer_code, r.document))
    return lines


def _customer_line(severity: str, code: str, message: str, c: Customer) -> ReportLine:
    return ReportLine(severity, code, message, c.erp_code or "", c.legal_name)


def summary(session: Session, tenant: Tenant) -> dict[str, int]:
    t = tenant.id

    def count(query) -> int:
        return session.scalar(query) or 0

    return {
        "clienti": count(select(func.count()).select_from(Customer).where(Customer.tenant_id == t)),
        "fatture": count(
            select(func.count())
            .select_from(Invoice)
            .where(Invoice.tenant_id == t, Invoice.document_type.not_in(CREDIT_NOTE_TYPES))
        ),
        "note di credito": count(
            select(func.count())
            .select_from(Invoice)
            .where(Invoice.tenant_id == t, Invoice.document_type.in_(CREDIT_NOTE_TYPES))
        ),
        "rate": count(
            select(func.count()).select_from(Installment).where(Installment.tenant_id == t)
        ),
        "rate senza scadenza (da calcolare in Fase 4)": count(
            select(func.count())
            .select_from(Installment)
            .where(Installment.tenant_id == t, Installment.due_date.is_(None))
        ),
    }


def write_csv(lines: list[ReportLine], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\n")
        w.writerow(
            [
                "gravita",
                "codice",
                "messaggio",
                "codice_cliente",
                "cliente",
                "documento",
                "file",
                "riferimento",
            ]
        )
        for r in lines:
            w.writerow(
                [
                    r.severity,
                    r.code,
                    r.message,
                    r.customer_code,
                    r.customer_name,
                    r.document,
                    r.source_file,
                    r.source_ref,
                ]
            )


def format_report(lines: list[ReportLine], limit_per_code: int = 5) -> str:
    out = []
    counts = Counter((r.severity, r.code) for r in lines)
    shown: Counter = Counter()
    current = None
    for r in lines:
        key = (r.severity, r.code)
        if key != current:
            current = key
            out.append(f"\n[{r.severity}] {r.code}: {counts[key]}")
        shown[key] += 1
        if shown[key] <= limit_per_code:
            who = " ".join(x for x in (r.customer_code, r.customer_name) if x)
            where = " ".join(x for x in (r.document, r.source_file, r.source_ref) if x)
            out.append(
                f"   - {r.message}"
                + (f" | {who}" if who else "")
                + (f" | {where}" if where else "")
            )
        elif shown[key] == limit_per_code + 1:
            out.append(f"   ... altre {counts[key] - limit_per_code} (vedi CSV)")
    return "\n".join(out) if out else "\nNessuna anomalia."
