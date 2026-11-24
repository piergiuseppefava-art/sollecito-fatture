"""Aggiornamento dello scadenzario: scadenze mancanti e note di credito. Idempotente.

1. Rate senza scadenza: si calcola dai termini del cliente. Se l'importazione ha creato una
   "rata unica da calcolare" (nessun dato di pagamento affidabile) e i termini prevedono più
   rate, la si divide: la rata 1 viene aggiornata e le successive aggiunte (nulla si cancella).
2. Note di credito collegate a una fattura: allocazione confermata sulle rate della fattura,
   dalla più vecchia ancora aperta. Il credito che avanza, e le note non collegate, restano
   credito disponibile del cliente (aging.py): non si attribuiscono a una rata a caso.

Ogni modifica lascia un evento; se non c'è nulla da fare non si scrive nulla.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import Allocation, Customer, Event, ImportIssue, Installment, Invoice, Tenant
from app.models.enums import (
    CREDIT_NOTE_TYPES,
    ActorType,
    AllocationMethod,
    AllocationStatus,
    DueDateSource,
)
from app.models.views import installment_balance as ib
from app.receivables.terms import TermsRule, due_dates, schedule

ACTOR = "scheduler"
# Anomalie d'importazione che indicano una rata unica pari al totale, da calcolare.
PLACEHOLDER_CODES = ("senza_dati_pagamento", "rate_non_quadrano")


@dataclass
class ApplyResult:
    due_dates_filled: int = 0
    installments_added: int = 0
    credit_note_allocations: int = 0
    credit_note_amount: Decimal = Decimal("0.00")
    unresolved: list[str] = field(default_factory=list)  # fatture senza termini utilizzabili

    @property
    def changed(self) -> bool:
        return bool(
            self.due_dates_filled or self.installments_added or self.credit_note_allocations
        )


def terms_for_customer(cfg: TenantConfig, customer: Customer) -> tuple[TermsRule, str] | None:
    """Regola dei termini e da dove viene: eccezione, codice gestionale o predefinito."""
    if customer.erp_code and customer.erp_code in cfg.payment_terms_overrides:
        entry = cfg.payment_terms_overrides[customer.erp_code]
        return cfg.terms_rule(entry["terms"], entry.get("excluded_months")), "eccezione cliente"
    if customer.erp_payment_code and customer.erp_payment_code in cfg.payment_terms:
        entry = cfg.payment_terms[customer.erp_payment_code]
        source = f"codice gestionale {customer.erp_payment_code}"
        return cfg.terms_rule(entry["terms"], entry.get("excluded_months")), source
    if cfg.scheduling.default_terms:
        return cfg.terms_rule(cfg.scheduling.default_terms), "termini predefiniti"
    return None


def _event(
    session: Session,
    tenant_id: int,
    event_type: str,
    entity_type: str,
    entity_id: int,
    customer_id: int,
    payload: dict,
) -> None:
    session.add(
        Event(
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor=ACTOR,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            customer_id=customer_id,
            payload=payload,
        )
    )


def fill_due_dates(
    session: Session, cfg: TenantConfig, tenant: Tenant, result: ApplyResult
) -> None:
    pending = session.execute(
        select(Invoice, Customer)
        .join(
            Customer,
            (Customer.tenant_id == Invoice.tenant_id) & (Customer.id == Invoice.customer_id),
        )
        .where(
            Invoice.tenant_id == tenant.id,
            Invoice.document_type.not_in(CREDIT_NOTE_TYPES),
            Invoice.id.in_(
                select(Installment.invoice_id).where(
                    Installment.tenant_id == tenant.id, Installment.due_date.is_(None)
                )
            ),
        )
        .order_by(Invoice.issue_date, Invoice.number)
    ).all()
    # Rate uniche "da calcolare" create dall'importazione: solo queste si possono dividere.
    placeholders = set(
        session.scalars(
            select(ImportIssue.entity_id).where(
                ImportIssue.tenant_id == tenant.id,
                ImportIssue.entity_type == "invoice",
                ImportIssue.code.in_(PLACEHOLDER_CODES),
            )
        )
    )
    for invoice, customer in pending:
        resolved = terms_for_customer(cfg, customer)
        if resolved is None:
            result.unresolved.append(f"{invoice.document_type}:{invoice.number}")
            continue
        rule, source = resolved
        installments = list(invoice.installments)
        has_allocations = session.scalar(
            select(func.count())
            .select_from(Allocation)
            .where(
                Allocation.tenant_id == tenant.id,
                Allocation.installment_id.in_([i.id for i in installments]),
            )
        )
        changes = []
        single = len(installments) == 1 and installments[0].due_date is None
        placeholder = single and invoice.id in placeholders
        if placeholder and rule.terms.installments > 1 and not has_allocations:
            first = installments[0]
            planned = schedule(rule, invoice.issue_date, first.amount)
            (first.due_date, first.amount), rest = planned[0], planned[1:]
            first.due_date_source = DueDateSource.TERMS
            changes.append(
                {"rata": 1, "scadenza": first.due_date.isoformat(), "importo": str(first.amount)}
            )
            for seq, (due, amount) in enumerate(rest, start=2):
                session.add(
                    Installment(
                        tenant_id=tenant.id,
                        invoice_id=invoice.id,
                        seq=seq,
                        due_date=due,
                        due_date_source=DueDateSource.TERMS,
                        amount=amount,
                        payment_method=first.payment_method,
                        iban=first.iban,
                    )
                )
                result.installments_added += 1
                changes.append({"rata": seq, "scadenza": due.isoformat(), "importo": str(amount)})
        else:
            dates = due_dates(rule, invoice.issue_date)
            if len(dates) != len(installments):
                # Numero di rate diverso dai termini: quale data a quale rata è incerto.
                result.unresolved.append(f"{invoice.document_type}:{invoice.number}")
                continue
            for inst, due in zip(installments, dates, strict=True):
                if inst.due_date is None:
                    inst.due_date, inst.due_date_source = due, DueDateSource.TERMS
                    changes.append({"rata": inst.seq, "scadenza": due.isoformat()})
        result.due_dates_filled += len(changes)
        _event(
            session,
            tenant.id,
            "due_dates_computed",
            "invoice",
            invoice.id,
            customer.id,
            {"termini": rule.terms.code, "origine": source, "rate": changes},
        )
    session.flush()


def apply_credit_notes(session: Session, tenant: Tenant, result: ApplyResult) -> None:
    used = (
        select(Allocation.credit_note_id, func.sum(Allocation.amount).label("used"))
        .where(Allocation.tenant_id == tenant.id, Allocation.status == AllocationStatus.CONFIRMED)
        .group_by(Allocation.credit_note_id)
        .subquery()
    )
    notes = session.execute(
        select(Invoice, func.coalesce(used.c.used, 0))
        .outerjoin(used, used.c.credit_note_id == Invoice.id)
        .where(
            Invoice.tenant_id == tenant.id,
            Invoice.document_type.in_(CREDIT_NOTE_TYPES),
            Invoice.related_invoice_id.is_not(None),
            Invoice.total_amount > func.coalesce(used.c.used, 0),
        )
        .order_by(Invoice.issue_date, Invoice.number)
    ).all()
    now = datetime.now(UTC)
    for note, already in notes:
        related = session.get(Invoice, note.related_invoice_id)
        if related is None or related.customer_id != note.customer_id:
            continue  # cliente diverso: lo segnala il report, non si applica
        available = note.total_amount - Decimal(already)
        balances = session.execute(
            select(ib.c.installment_id, ib.c.residual, ib.c.seq)
            .where(ib.c.tenant_id == tenant.id, ib.c.invoice_id == related.id, ib.c.residual > 0)
            .order_by(ib.c.due_date.asc().nulls_last(), ib.c.seq)
        ).all()
        applied = []
        for installment_id, residual, seq in balances:
            if available <= 0:
                break
            amount = min(available, residual)
            session.add(
                Allocation(
                    tenant_id=tenant.id,
                    installment_id=installment_id,
                    credit_note_id=note.id,
                    amount=amount,
                    status=AllocationStatus.CONFIRMED,
                    method=AllocationMethod.CREDIT_NOTE,
                    confidence=Decimal("1"),
                    confirmed_at=now,
                    confirmed_by=ACTOR,
                )
            )
            session.flush()  # i trigger controllano i limiti a ogni allocazione
            available -= amount
            applied.append({"rata": seq, "importo": str(amount)})
            result.credit_note_allocations += 1
            result.credit_note_amount += amount
        if applied:
            _event(
                session,
                tenant.id,
                "credit_note_applied",
                "invoice",
                note.id,
                note.customer_id,
                {
                    "fattura": related.number,
                    "allocazioni": applied,
                    "credito_residuo": str(available),
                },
            )


def update_schedule(session: Session, cfg: TenantConfig, tenant: Tenant) -> ApplyResult:
    result = ApplyResult()
    fill_due_dates(session, cfg, tenant, result)
    apply_credit_notes(session, tenant, result)
    session.flush()
    return result
