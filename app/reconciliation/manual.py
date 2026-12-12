"""Decisioni di una persona sulla coda della riconciliazione (prima della dashboard).

Ogni azione lascia un evento con l'autore. Le decisioni di una persona non vengono
rimesse in discussione dalle esecuzioni successive del motore. Confermare o abbinare a
mano insegna l'IBAN dell'ordinante al cliente.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Allocation,
    BankTransaction,
    CustomerBankAccount,
    Event,
    ReconciliationResult,
    Tenant,
)
from app.models.enums import (
    ActorType,
    AllocationMethod,
    AllocationStatus,
    BankAccountStatus,
    ReconciliationOutcome,
    TransactionCategory,
)
from app.models.views import installment_balance as ib

Out = ReconciliationOutcome


class ManualError(ValueError):
    pass


@dataclass
class Context:
    session: Session
    tenant: Tenant
    user: str
    now: datetime

    @classmethod
    def make(cls, session: Session, tenant: Tenant, user: str) -> "Context":
        if not user:
            raise ManualError("serve il nome di chi decide")
        return cls(session, tenant, user, datetime.now(UTC))


def _load(ctx: Context, tx_id: int) -> tuple[BankTransaction, ReconciliationResult]:
    tx = ctx.session.scalar(
        select(BankTransaction).where(
            BankTransaction.tenant_id == ctx.tenant.id, BankTransaction.id == tx_id
        )
    )
    if tx is None:
        raise ManualError(f"movimento {tx_id} non trovato")
    result = ctx.session.scalar(
        select(ReconciliationResult).where(
            ReconciliationResult.tenant_id == ctx.tenant.id,
            ReconciliationResult.bank_transaction_id == tx_id,
        )
    )
    if result is None:
        raise ManualError(f"movimento {tx_id} non ancora elaborato: eseguire la riconciliazione")
    return tx, result


def _allocations(ctx: Context, tx_id: int, status: str) -> list[Allocation]:
    return list(
        ctx.session.scalars(
            select(Allocation).where(
                Allocation.tenant_id == ctx.tenant.id,
                Allocation.bank_transaction_id == tx_id,
                Allocation.status == status,
            )
        )
    )


def _event(ctx: Context, event_type: str, tx: BankTransaction, result, reason=None, **payload):
    ctx.session.add(
        Event(
            tenant_id=ctx.tenant.id,
            actor_type=ActorType.USER,
            actor=ctx.user,
            event_type=event_type,
            entity_type="bank_transaction",
            entity_id=tx.id,
            customer_id=result.customer_id,
            reason=reason,
            payload=payload,
        )
    )


def _set(ctx: Context, result: ReconciliationResult, outcome: str, rule: str, reason=None):
    result.outcome, result.rule, result.reason = outcome, rule, reason
    result.decided_by = ctx.user
    if outcome in (Out.QUEUED, Out.IGNORED):
        result.level = 5


def _learn_iban(ctx: Context, tx: BankTransaction, customer_ids: set[int]) -> str | None:
    if not tx.payer_iban or len(customer_ids) != 1:
        return None
    (cid,) = customer_ids
    row = ctx.session.scalar(
        select(CustomerBankAccount).where(
            CustomerBankAccount.tenant_id == ctx.tenant.id,
            CustomerBankAccount.customer_id == cid,
            CustomerBankAccount.iban == tx.payer_iban,
        )
    )
    if row is None:
        row = CustomerBankAccount(
            tenant_id=ctx.tenant.id,
            customer_id=cid,
            iban=tx.payer_iban,
            learned_from_transaction_id=tx.id,
        )
        ctx.session.add(row)
    elif row.status == BankAccountStatus.REJECTED:
        return None  # una persona ha già detto di no: non si cambia di nascosto
    row.status = BankAccountStatus.CONFIRMED
    row.decided_at, row.decided_by = ctx.now, ctx.user
    row.note = "confermato con un abbinamento manuale"
    return tx.payer_iban


def confirm(ctx: Context, tx_id: int) -> list[Allocation]:
    """Conferma le allocazioni proposte per un movimento."""
    tx, result = _load(ctx, tx_id)
    proposed = _allocations(ctx, tx_id, AllocationStatus.PROPOSED)
    if not proposed:
        raise ManualError(f"movimento {tx_id}: nessuna proposta da confermare")
    for a in proposed:
        a.status = AllocationStatus.CONFIRMED
        a.confirmed_at, a.confirmed_by = ctx.now, ctx.user
        ctx.session.flush()  # i trigger controllano dovuto e disponibile
    customers = {_customer_of(ctx, a.installment_id) for a in proposed}
    _set(ctx, result, Out.MATCHED, result.rule, "proposta confermata")
    iban = _learn_iban(ctx, tx, customers)
    _event(ctx, "payment_confirmed", tx, result, allocazioni=[a.id for a in proposed], iban=iban)
    ctx.session.flush()
    return proposed


def reject(ctx: Context, tx_id: int, reason: str) -> None:
    """Rifiuta le proposte: il movimento torna in coda e il motore non lo ripropone."""
    tx, result = _load(ctx, tx_id)
    proposed = _allocations(ctx, tx_id, AllocationStatus.PROPOSED)
    if not proposed:
        raise ManualError(f"movimento {tx_id}: nessuna proposta da rifiutare")
    for a in proposed:
        ctx.session.delete(a)  # le proposte mai confermate si possono cancellare
    _set(ctx, result, Out.QUEUED, "proposta_rifiutata", reason)
    _event(ctx, "payment_proposal_rejected", tx, result, reason)
    ctx.session.flush()


def allocate(
    ctx: Context, tx_id: int, targets: list[tuple[int, Decimal | None]]
) -> list[Allocation]:
    """Abbina a mano un movimento a rate indicate (importo = residuo se non indicato)."""
    tx, result = _load(ctx, tx_id)
    if tx.amount <= 0:
        raise ManualError(f"movimento {tx_id}: non è un accredito")
    if _allocations(ctx, tx_id, AllocationStatus.CONFIRMED):
        raise ManualError(f"movimento {tx_id}: ha già allocazioni confermate (annullarle prima)")
    for a in _allocations(ctx, tx_id, AllocationStatus.PROPOSED):
        ctx.session.delete(a)
    ctx.session.flush()
    remaining = tx.amount
    created = []
    for installment_id, amount in targets:
        row = ctx.session.execute(
            select(ib.c.residual, ib.c.customer_id).where(
                ib.c.tenant_id == ctx.tenant.id, ib.c.installment_id == installment_id
            )
        ).first()
        if row is None:
            raise ManualError(f"rata {installment_id} non trovata")
        part = amount if amount is not None else min(Decimal(row.residual), remaining)
        if part <= 0:
            raise ManualError(f"rata {installment_id}: importo da allocare nullo")
        alloc = Allocation(
            tenant_id=ctx.tenant.id,
            installment_id=installment_id,
            bank_transaction_id=tx.id,
            amount=part,
            status=AllocationStatus.CONFIRMED,
            method=AllocationMethod.MANUAL,
            confidence=Decimal("1"),
            confirmed_at=ctx.now,
            confirmed_by=ctx.user,
        )
        ctx.session.add(alloc)
        ctx.session.flush()  # i trigger rifiutano importi oltre il dovuto o il disponibile
        created.append(alloc)
        remaining -= part
    customers = {_customer_of(ctx, a.installment_id) for a in created}
    result.customer_id = customers.pop() if len(customers) == 1 else result.customer_id
    note = f"non allocati {remaining}" if remaining > 0 else None
    _set(ctx, result, Out.MATCHED, "manuale", note)
    result.level = 5
    iban = _learn_iban(ctx, tx, {_customer_of(ctx, a.installment_id) for a in created})
    _event(
        ctx, "payment_allocated_manually", tx, result, note,
        allocazioni=[{"rata": a.installment_id, "importo": str(a.amount)} for a in created],
        iban=iban,
    )  # fmt: skip
    ctx.session.flush()
    return created


def ignore(ctx: Context, tx_id: int, reason: str) -> None:
    """Il movimento non paga fatture (es. vendita di rottami): esce dalla coda."""
    if not reason:
        raise ManualError("serve il motivo")
    tx, result = _load(ctx, tx_id)
    if _allocations(ctx, tx_id, AllocationStatus.CONFIRMED):
        raise ManualError(f"movimento {tx_id}: ha allocazioni confermate (annullarle prima)")
    for a in _allocations(ctx, tx_id, AllocationStatus.PROPOSED):
        ctx.session.delete(a)
    if result.category == TransactionCategory.CUSTOMER_PAYMENT:
        result.category = TransactionCategory.OTHER_INCOME
    _set(ctx, result, Out.IGNORED, "ignorato_manuale", reason)
    _event(ctx, "transaction_ignored", tx, result, reason)
    ctx.session.flush()


def cancel(ctx: Context, tx_id: int, reason: str) -> list[Allocation]:
    """Annulla le allocazioni confermate di un movimento (abbinamento sbagliato)."""
    if not reason:
        raise ManualError("serve il motivo")
    tx, result = _load(ctx, tx_id)
    confirmed = _allocations(ctx, tx_id, AllocationStatus.CONFIRMED)
    if not confirmed:
        raise ManualError(f"movimento {tx_id}: nessuna allocazione confermata")
    for a in confirmed:
        a.status = AllocationStatus.CANCELLED
        a.cancelled_at, a.cancelled_by, a.cancel_reason = ctx.now, ctx.user, reason
    _set(ctx, result, Out.QUEUED, "annullato_manuale", reason)
    _event(ctx, "allocations_cancelled", tx, result, reason, allocazioni=[a.id for a in confirmed])
    ctx.session.flush()
    return confirmed


def decide_iban(ctx: Context, row_id: int, accept: bool) -> CustomerBankAccount:
    row = ctx.session.scalar(
        select(CustomerBankAccount).where(
            CustomerBankAccount.tenant_id == ctx.tenant.id, CustomerBankAccount.id == row_id
        )
    )
    if row is None:
        raise ManualError(f"IBAN {row_id} non trovato")
    row.status = BankAccountStatus.CONFIRMED if accept else BankAccountStatus.REJECTED
    row.decided_at, row.decided_by = ctx.now, ctx.user
    ctx.session.add(
        Event(
            tenant_id=ctx.tenant.id,
            actor_type=ActorType.USER,
            actor=ctx.user,
            event_type="iban_confirmed" if accept else "iban_rejected",
            entity_type="customer_bank_account",
            entity_id=row.id,
            customer_id=row.customer_id,
            payload={"iban": row.iban},
        )
    )
    ctx.session.flush()
    return row


def _customer_of(ctx: Context, installment_id: int) -> int:
    """Il cliente della rata (c'è sempre: l'allocazione la richiama)."""
    customer_id: int = ctx.session.execute(
        select(ib.c.customer_id).where(
            ib.c.tenant_id == ctx.tenant.id, ib.c.installment_id == installment_id
        )
    ).scalar_one()
    return customer_id
