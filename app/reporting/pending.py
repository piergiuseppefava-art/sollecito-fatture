"""Le cose che aspettano una persona, contate alla data di lavoro.

Le usano la dashboard Streamlit (righe di Oggi) e l'interfaccia web (notifiche, cose da fare).
"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import (
    BankTransaction,
    DunningAction,
    Event,
    ImportIssue,
    Message,
    ReconciliationResult,
    Tenant,
)
from app.models.enums import (
    ActionStatus,
    MessageDirection,
    MessageStatus,
    ReconciliationOutcome,
)
from app.reconciliation.bank_data import coverage


@dataclass
class Pending:
    statements: int  # conti con l'estratto obbligatorio non aggiornato alla data di lavoro
    approvals: int  # azioni del motore da approvare
    reconciliation: int  # movimenti con proposta o in coda manuale
    replies: int  # risposte dei clienti da guardare
    anomalies: int  # anomalie aperte nei file importati

    @property
    def total(self) -> int:
        return (
            self.statements + self.approvals + self.reconciliation + self.replies + self.anomalies
        )


def stale_accounts(session: Session, cfg: TenantConfig, tenant: Tenant, day: date) -> list:
    """Conti con l'estratto obbligatorio non aggiornato alla data di lavoro."""
    cov = coverage(session, cfg, tenant)
    return [
        a
        for a in cfg.bank_accounts
        if a.statement_required and (cov[a.key] is None or cov[a.key] < day)
    ]


def pending(session: Session, cfg: TenantConfig, tenant: Tenant, day: date) -> Pending:
    tid = tenant.id
    count = lambda q: session.scalar(q) or 0  # noqa: E731
    return Pending(
        statements=len(stale_accounts(session, cfg, tenant, day)),
        approvals=count(select(func.count(DunningAction.id)).where(
            DunningAction.tenant_id == tid,
            DunningAction.status == ActionStatus.PENDING_APPROVAL)),
        reconciliation=count(
            select(func.count(ReconciliationResult.id))
            .join(BankTransaction, (BankTransaction.tenant_id == ReconciliationResult.tenant_id)
                  & (BankTransaction.id == ReconciliationResult.bank_transaction_id))
            .where(ReconciliationResult.tenant_id == tid,
                   ReconciliationResult.outcome.in_([ReconciliationOutcome.PROPOSED,
                                                     ReconciliationOutcome.QUEUED]),
                   BankTransaction.booking_date <= day)),
        replies=count(select(func.count(Message.id)).where(
            Message.tenant_id == tid, Message.direction == MessageDirection.INBOUND,
            Message.status == MessageStatus.TO_REVIEW)),
        anomalies=count(select(func.count(ImportIssue.id)).where(
            ImportIssue.tenant_id == tid, ImportIssue.resolved_at.is_(None))),
    )  # fmt: skip


def last_engine_day(session: Session, tenant: Tenant) -> str | None:
    """Ultimo giorno (AAAA-MM-GG) in cui il motore dei solleciti è stato eseguito."""
    return session.scalar(
        select(func.max(Event.payload["data"].astext)).where(
            Event.tenant_id == tenant.id, Event.event_type == "dunning_run"
        )
    )
