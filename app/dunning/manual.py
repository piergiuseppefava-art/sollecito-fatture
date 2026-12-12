"""Decisioni di una persona sui solleciti: blocchi, promesse, approvazioni.

Ogni decisione lascia un evento con l'autore. Approvare e scartare un'azione sono nel
motore (`approve`, `discard`), perché li usa anche l'operatore simulato.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.dunning.engine import ACTOR, DunningError, approve, discard, required
from app.models import (
    Contact,
    Customer,
    DunningAction,
    DunningActionItem,
    DunningCase,
    Event,
    Hold,
    Invoice,
    Promise,
    Tenant,
)
from app.models.enums import (
    CREDIT_NOTE_TYPES,
    ActionIssue,
    ActionKind,
    ActionStatus,
    ActorType,
    CaseStatus,
    HoldReason,
    PromiseSource,
    PromiseStatus,
)

__all__ = [
    "approve", "block", "create_hold", "create_promise", "discard", "dispute_invoice",
    "complete_task", "find_action", "find_customer", "promise", "release", "undo_dispute",
]  # fmt: skip


def _check_person(who: str) -> None:
    if not who or who == ACTOR:
        raise DunningError("serve il nome di chi decide")


def _event(session, tenant, who, event_type, entity_type, entity_id, customer_id, reason, payload,
           actor_type=ActorType.USER):  # fmt: skip
    session.add(
        Event(
            tenant_id=tenant.id,
            actor_type=actor_type,
            actor=who,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            customer_id=customer_id,
            reason=reason,
            payload=payload,
        )
    )


def find_customer(session: Session, tenant: Tenant, ref: str) -> Customer:
    """Cliente dal codice del gestionale (es. C0017) o dall'id."""
    query = select(Customer).where(Customer.tenant_id == tenant.id)
    found = session.scalars(query.where(Customer.erp_code == ref)).all()
    if not found and ref.isdigit():
        found = session.scalars(query.where(Customer.id == int(ref))).all()
    if len(found) != 1:
        raise DunningError(f"cliente {ref!r} non trovato" if not found else f"{ref!r} ambiguo")
    return found[0]


def find_action(session: Session, tenant: Tenant, action_id: int) -> DunningAction:
    action = session.scalar(
        select(DunningAction).where(
            DunningAction.tenant_id == tenant.id, DunningAction.id == action_id
        )
    )
    if action is None:
        raise DunningError(f"azione {action_id} non trovata")
    return action


def block(
    session: Session,
    tenant: Tenant,
    customer: Customer,
    who: str,
    note: str,
    *,
    on: date,
    reason: str = HoldReason.OTHER,
    invoice_number: str | None = None,
    until: date | None = None,
) -> Hold:
    """Blocca il sollecito di un cliente o di una sola fattura (fino a revoca o a una data)."""
    _check_person(who)
    if not note.strip():
        raise DunningError("serve il motivo del blocco")
    if reason not in {r.value for r in HoldReason}:
        raise DunningError(f"ragione non valida: {', '.join(r.value for r in HoldReason)}")
    if until is not None and until < on:
        raise DunningError("la data di fine precede l'inizio")
    invoice_id = None
    if invoice_number:
        invoice = session.scalar(
            select(Invoice).where(
                Invoice.tenant_id == tenant.id,
                Invoice.customer_id == customer.id,
                Invoice.number == invoice_number,
                Invoice.document_type.not_in(CREDIT_NOTE_TYPES),
            )
        )
        if invoice is None:
            raise DunningError(f"fattura {invoice_number} del cliente non trovata")
        invoice_id = invoice.id
    return create_hold(session, tenant, customer.id, who, note, on=on, reason=reason,
                       invoice_id=invoice_id, until=until)  # fmt: skip


def create_hold(
    session: Session,
    tenant: Tenant,
    customer_id: int,
    who: str,
    note: str,
    *,
    on: date,
    reason: str,
    invoice_id: int | None = None,
    until: date | None = None,
    actor_type: str = ActorType.USER,
) -> Hold:
    """Registra il blocco (già controllato) e il suo evento. Usato anche dal classificatore."""
    hold = Hold(
        tenant_id=tenant.id,
        customer_id=customer_id,
        invoice_id=invoice_id,
        reason=reason,
        note=note,
        starts_on=on,
        expires_on=until,
        created_by=who,
    )
    session.add(hold)
    session.flush()
    _event(session, tenant, who, "hold_created", "hold", hold.id, customer_id, reason,
           {"data": on.isoformat(), "fattura": invoice_id,
            "fino": until.isoformat() if until else None}, actor_type)  # fmt: skip
    return hold


def release(session: Session, tenant: Tenant, hold_id: int, who: str, *, on: date) -> Hold:
    _check_person(who)
    hold = session.scalar(select(Hold).where(Hold.tenant_id == tenant.id, Hold.id == hold_id))
    if hold is None:
        raise DunningError(f"blocco {hold_id} non trovato")
    if hold.released_at is not None:
        raise DunningError(f"blocco {hold_id} già revocato")
    hold.released_at, hold.released_by = datetime.now(UTC), who
    session.flush()
    _event(session, tenant, who, "hold_released", "hold", hold.id, hold.customer_id, None,
           {"data": on.isoformat()})  # fmt: skip
    return hold


def dispute_invoice(session: Session, tenant: Tenant, invoice: Invoice, who: str, note: str,
                    *, on: date) -> Hold | None:  # fmt: skip
    """Fattura contestata: il motore smette di sollecitarla finché la contestazione resta.
    Niente doppioni: se è già contestata non si crea un altro blocco (restituisce None)."""
    _check_person(who)
    if not note.strip():
        raise DunningError("serve il motivo della contestazione")
    if invoice.tenant_id != tenant.id or invoice.document_type in CREDIT_NOTE_TYPES:
        raise DunningError("fattura non trovata")
    existing = session.scalar(
        select(Hold.id).where(
            Hold.tenant_id == tenant.id, Hold.invoice_id == invoice.id,
            Hold.reason == HoldReason.DISPUTE, Hold.released_at.is_(None),
            (Hold.expires_on.is_(None)) | (Hold.expires_on >= on),
        ).limit(1)
    )  # fmt: skip
    if existing:
        return None
    return create_hold(session, tenant, invoice.customer_id, who, note.strip()[:2000], on=on,
                       reason=HoldReason.DISPUTE, invoice_id=invoice.id)  # fmt: skip


def undo_dispute(session: Session, tenant: Tenant, invoice: Invoice, who: str,
                 *, on: date) -> int:  # fmt: skip
    """Toglie le contestazioni attive della fattura (non i blocchi su tutto il cliente)."""
    holds = session.scalars(
        select(Hold).where(
            Hold.tenant_id == tenant.id, Hold.invoice_id == invoice.id,
            Hold.reason == HoldReason.DISPUTE, Hold.released_at.is_(None),
        )
    ).all()  # fmt: skip
    for h in holds:
        release(session, tenant, h.id, who, on=on)
    return len(holds)


def complete_task(session: Session, tenant: Tenant, action: DunningAction, who: str,
                  note: str, *, on: date) -> None:  # fmt: skip
    """Attività di una persona (telefonata, recupero legale) segnata come fatta, con l'esito."""
    _check_person(who)
    if action.tenant_id != tenant.id or action.kind != ActionKind.TASK:
        raise DunningError(f"azione {action.id}: non è un'attività")
    if action.status != ActionStatus.APPROVED:
        raise DunningError(f"azione {action.id}: non è un'attività da fare ({action.status})")
    if not note.strip():
        raise DunningError("scrivi com'è andata")
    action.status = ActionStatus.DONE
    session.flush()
    _event(session, tenant, who, "dunning_task_done", "dunning_action", action.id,
           action.customer_id, note.strip()[:2000],
           {"data": on.isoformat(), "livello": action.level})  # fmt: skip


def promise(
    session: Session,
    tenant: Tenant,
    customer: Customer,
    who: str,
    promised_date: date,
    *,
    on: date,
    amount: Decimal | None = None,
    source: str = PromiseSource.PHONE,
    cfg: TenantConfig | None = None,
) -> Promise:
    """Registra una promessa di pagamento: sospende il sollecito fino alla data promessa.

    Con la configurazione e `dunning.promise_confirmation` attivo, propone anche l'avviso
    di conferma al cliente con le fatture scadute.
    """
    _check_person(who)
    return create_promise(session, tenant, customer, who, promised_date, on=on, amount=amount,
                          source=source, cfg=cfg)  # fmt: skip


def create_promise(
    session: Session,
    tenant: Tenant,
    customer: Customer,
    who: str,
    promised_date: date,
    *,
    on: date,
    amount: Decimal | None = None,
    source: str = PromiseSource.PHONE,
    cfg: TenantConfig | None = None,
    message_id: int | None = None,
    actor_type: str = ActorType.USER,
) -> Promise:
    """Controlla e registra la promessa (con l'avviso di conferma, se configurato)."""
    if promised_date < on:
        raise DunningError("la data promessa è già passata")
    if amount is not None and amount <= 0:
        raise DunningError("l'importo promesso deve essere positivo")
    if source not in {s.value for s in PromiseSource}:
        raise DunningError(f"fonte non valida: {', '.join(s.value for s in PromiseSource)}")
    case = session.scalar(
        select(DunningCase).where(
            DunningCase.tenant_id == tenant.id,
            DunningCase.customer_id == customer.id,
            DunningCase.status == CaseStatus.OPEN,
        )
    )
    row = Promise(
        tenant_id=tenant.id,
        customer_id=customer.id,
        dunning_case_id=case.id if case else None,
        promised_date=promised_date,
        amount=amount,
        source=source,
        status=PromiseStatus.OPEN,
        created_by=who,
        message_id=message_id,
    )
    session.add(row)
    session.flush()
    _event(session, tenant, who, "promise_created", "promise", row.id, customer.id, source,
           {"data": on.isoformat(), "promessa": promised_date.isoformat(),
            "importo": str(amount) if amount else None, "messaggio": message_id},
           actor_type)  # fmt: skip
    if cfg is not None and cfg.dunning.promise_confirmation.enabled:
        _confirm_promise(session, cfg, tenant, customer, row, on)
    return row


def _confirm_promise(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    customer: Customer,
    promise_row: Promise,
    on: date,
) -> DunningAction | None:
    from app.receivables.aging import installment_lines

    dc = cfg.dunning
    lines = [
        x
        for x in installment_lines(
            session, cfg, tenant.id, on, customer_id=customer.id, open_only=True,
            payments_as_of=on - timedelta(days=dc.bank_data_lag_days),
        )
        if x.days_overdue and x.residual >= dc.min_installment_residual
    ]  # fmt: skip
    if not lines:
        return None
    has_email = session.scalar(
        select(Contact.id)
        .where(
            Contact.tenant_id == tenant.id,
            Contact.customer_id == customer.id,
            Contact.active,
            Contact.email.is_not(None),
        )
        .limit(1)
    )
    issues = [] if has_email else [ActionIssue.NO_EMAIL]
    notice = dc.promise_confirmation
    needs_person = notice.requires_approval or bool(issues)
    action = DunningAction(
        tenant_id=tenant.id,
        customer_id=customer.id,
        # Da approvare: fuori dalla pratica, altrimenti il motore la tratterebbe come un suo
        # sollecito in attesa e la supererebbe (ne ammette uno solo per pratica).
        dunning_case_id=None if notice.requires_approval else promise_row.dunning_case_id,
        kind=ActionKind.NOTICE,
        level=notice.template,
        channel="email",
        template=notice.template,
        planned_on=on,
        status=ActionStatus.PENDING_APPROVAL if needs_person else ActionStatus.APPROVED,
        requires_approval=needs_person,
        issues=issues,
        total=sum(x.residual for x in lines),
        decided_on=None if needs_person else on,
        decided_by=None if needs_person else ACTOR,
    )
    session.add(action)
    session.flush()
    for x in lines:
        session.add(
            DunningActionItem(
                tenant_id=tenant.id,
                action_id=action.id,
                installment_id=x.installment_id,
                due_date=x.due_date,
                residual=x.residual,
                days_overdue=(on - required(x.effective_due_date, "scadenza")).days,
            )
        )
    session.add(
        Event(
            tenant_id=tenant.id,
            actor_type=ActorType.SYSTEM,
            actor=ACTOR,
            event_type="dunning_action_proposed",
            entity_type="dunning_action",
            entity_id=action.id,
            customer_id=customer.id,
            payload={"data": on.isoformat(), "livello": action.level, "stato": action.status,
                     "totale": str(action.total), "promessa": promise_row.id},
        )
    )  # fmt: skip
    session.flush()
    return action
