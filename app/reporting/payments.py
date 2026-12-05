"""Incassi: coda da verificare, movimenti con l'esito, IBAN da confermare, estratti conto.

Sola lettura: le decisioni passano da `app.reconciliation.manual` e `bank_data`. Il testo
della banca (ordinante, causale) è scritto da altri: si mostra solo come testo.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import (
    Allocation,
    BankTransaction,
    CustomerBankAccount,
    Installment,
    Invoice,
    ReconciliationResult,
    Tenant,
)
from app.models.enums import AllocationStatus, BankAccountStatus, ReconciliationOutcome
from app.pipeline import QueueItem, reconciliation_queue
from app.reconciliation.bank_data import RELEASE_REASONS, bank_data_status, open_blocks
from app.reporting.invoices import customer_names

Out = ReconciliationOutcome
MATCH_BY = {  # come è stato riconosciuto il cliente
    "iban": "dall'IBAN",
    "nome": "dal nome",
    "nome_troncato": "dal nome",
    "fattura": "dal numero di fattura",
    "persona": "dalla persona",
}
OUTCOME_WORDS = {
    Out.MATCHED: "Abbinato", Out.PROPOSED: "Da confermare", Out.QUEUED: "Da abbinare",
    Out.IGNORED: "Non paga fatture", Out.REVERSED: "Stornato", Out.REFUNDED: "Restituito",
    Out.LINKED: "Collegato", None: "Non elaborato",
}  # fmt: skip
OUTCOME_TONES = {Out.MATCHED: "ok", Out.PROPOSED: "warn", Out.QUEUED: "warn", None: "blue"}
CATEGORY_WORDS = {
    "customer_payment": "incasso da cliente", "riba_credit": "accredito RiBa",
    "riba_return": "RiBa insoluta", "internal_transfer": "giroconto",
    "refund": "restituzione", "bank_fee": "spese bancarie", "other_income": "altro accredito",
    "outgoing": "uscita",
}  # fmt: skip


@dataclass
class QueueRow:
    item: QueueItem
    account: str  # chiave del conto in configurazione

    @property
    def tx(self) -> BankTransaction:
        return self.item.tx

    @property
    def proposed(self) -> bool:
        return self.item.result.outcome == Out.PROPOSED

    @property
    def match_by(self) -> str | None:
        r = self.item.result
        return MATCH_BY.get(r.customer_match or "") if self.item.customer else None

    @property
    def proposal_total(self) -> Decimal:
        return sum((a.amount for a, _, _ in self.item.proposals), Decimal("0"))


def _accounts(cfg: TenantConfig) -> dict[str, str]:
    return {a.iban: a.key for a in cfg.bank_accounts}


def queue_rows(session: Session, cfg: TenantConfig, tenant: Tenant, day: date) -> list[QueueRow]:
    accounts = _accounts(cfg)
    return [QueueRow(item, accounts.get(item.tx.account_iban, item.tx.account_iban))
            for item in reconciliation_queue(session, tenant, until=day)]  # fmt: skip


@dataclass
class MovementRow:
    tx: BankTransaction
    account: str
    outcome: str | None
    category: str | None
    customer_id: int | None
    customer_name: str | None
    allocated: Decimal = Decimal("0.00")
    invoices: list[tuple[int, str]] = field(default_factory=list)  # (id fattura, numero)
    reason: str | None = None

    @property
    def status(self) -> str:
        return OUTCOME_WORDS.get(self.outcome, self.outcome or "")

    @property
    def tone(self) -> str:
        return OUTCOME_TONES.get(self.outcome, "")

    @property
    def can_cancel(self) -> bool:
        return self.outcome == Out.MATCHED and self.allocated > 0


def movement_rows(session: Session, cfg: TenantConfig, tenant_id: int,
                  day: date) -> list[MovementRow]:  # fmt: skip
    """Movimenti con data contabile fino al giorno, dal più recente."""
    accounts = _accounts(cfg)
    names = customer_names(session, tenant_id)
    allocated: dict[int, Decimal] = defaultdict(Decimal)
    invoices: dict[int, dict[int, str]] = defaultdict(dict)
    for tx_id, amount, inv_id, number in session.execute(
        select(Allocation.bank_transaction_id, Allocation.amount, Invoice.id, Invoice.number)
        .join(Installment, Installment.id == Allocation.installment_id)
        .join(Invoice, Invoice.id == Installment.invoice_id)
        .where(Allocation.tenant_id == tenant_id, Allocation.bank_transaction_id.is_not(None),
               Allocation.status == AllocationStatus.CONFIRMED)
    ):  # fmt: skip
        allocated[tx_id] += amount
        invoices[tx_id][inv_id] = number
    rows = []
    for tx, res in session.execute(
        select(BankTransaction, ReconciliationResult)
        .outerjoin(ReconciliationResult,
                   (ReconciliationResult.tenant_id == BankTransaction.tenant_id)
                   & (ReconciliationResult.bank_transaction_id == BankTransaction.id))
        .where(BankTransaction.tenant_id == tenant_id, BankTransaction.booking_date <= day)
        .order_by(BankTransaction.booking_date.desc(), BankTransaction.id.desc())
    ):  # fmt: skip
        cid = res.customer_id if res else None
        rows.append(MovementRow(
            tx, accounts.get(tx.account_iban, tx.account_iban), res.outcome if res else None,
            res.category if res else None, cid, names.get(cid) if cid else None,
            allocated.get(tx.id, Decimal("0.00")), sorted(invoices[tx.id].items()),
            res.reason if res else None,
        ))  # fmt: skip
    return rows


@dataclass
class IbanRow:
    account: CustomerBankAccount
    customer_name: str
    seen: BankTransaction | None  # movimento da cui è stato visto


def suggested_ibans(session: Session, tenant_id: int) -> list[IbanRow]:
    names = customer_names(session, tenant_id)
    rows = session.scalars(
        select(CustomerBankAccount)
        .where(CustomerBankAccount.tenant_id == tenant_id,
               CustomerBankAccount.status == BankAccountStatus.SUGGESTED)
        .order_by(CustomerBankAccount.id)
    ).all()  # fmt: skip
    return [IbanRow(r, names.get(r.customer_id, "?"),
                    session.get(BankTransaction, r.learned_from_transaction_id)
                    if r.learned_from_transaction_id else None) for r in rows]  # fmt: skip


@dataclass
class AccountState:
    key: str
    bank_name: str
    iban: str
    required: bool
    until: date | None
    late: bool


@dataclass
class StatementsState:
    required: date
    accounts: list[AccountState]
    blocks: list  # eventi `bank_statement_broken` ancora aperti
    unprocessed: int
    problems: list[str]
    reasons: dict[str, str] = field(default_factory=lambda: dict(RELEASE_REASONS))


def statements_state(session: Session, cfg: TenantConfig, tenant: Tenant,
                     day: date) -> StatementsState:  # fmt: skip
    status = bank_data_status(session, cfg, tenant, day)
    accounts = [
        AccountState(a.key, a.bank_name, a.iban, a.statement_required, status.coverage[a.key],
                     a.statement_required and (status.coverage[a.key] is None
                                               or status.coverage[a.key] < status.required))
        for a in cfg.bank_accounts
    ]  # fmt: skip
    return StatementsState(status.required, accounts, open_blocks(session, tenant),
                           status.unprocessed, status.problems)  # fmt: skip
