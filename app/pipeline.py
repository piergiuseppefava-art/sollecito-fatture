"""I passi di una giornata di lavoro (Fase 10), come li lancia l'interfaccia web.

Ordine consigliato: estratto conto del giorno e riconciliazione → motore → testi → invio →
ricezione e classificazione delle risposte. Ogni passo è idempotente o rifiuta di ripetersi
(il motore non torna indietro nelle date); ognuno lascia i suoi eventi.
"""

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.config import TenantConfig
from app.db import refresh_statistics
from app.dunning.engine import DayResult, run_day
from app.importers.cli import import_bank
from app.importers.common import FileResult
from app.messaging.cli import generate
from app.models import (
    Allocation,
    BankTransaction,
    Customer,
    Installment,
    Invoice,
    ReconciliationResult,
    Tenant,
)
from app.models.enums import AllocationStatus, ReconciliationOutcome
from app.receivables.apply import update_schedule
from app.reconciliation.engine import RunResult, reconcile
from app.reconciliation.llm import proposer_from_config
from app.replies.actions import ReplyResult, classify_all
from app.replies.inbound import sync_mailpit
from app.sending.delivery import sync_delivery
from app.sending.dispatcher import DispatchResult, Outbox
from app.sending.transport import Sender

ROOT = Path(__file__).resolve().parent.parent
UPLOADS = ROOT / "data" / "uploads"


def save_upload(cfg: TenantConfig, filename: str, data: bytes) -> Path:
    """Salva un file caricato dall'interfaccia (data/uploads/<azienda>/, fuori da git)."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name) or "file"
    # Il nome resta quello originale: il conto si riconosce dal nome del file.
    folder = UPLOADS / cfg.slug / f"{clock.now():%Y%m%d-%H%M%S-%f}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / safe
    path.write_bytes(data)
    return path


def import_bank_statement(
    session: Session, cfg: TenantConfig, tenant: Tenant, filename: str, data: bytes,
    account: str | None, until: date | None = None,
) -> tuple[FileResult, RunResult]:  # fmt: skip
    """Estratto conto caricato: importazione (idempotente), scadenze, riconciliazione.
    `until`: "aggiornato al" indicato da chi carica (altrimenti dal file)."""
    path = save_upload(cfg, filename, data)
    result = import_bank(session, cfg, tenant, path, account, until, analyze=False)
    update_schedule(session, cfg, tenant)
    run = reconcile(session, cfg, tenant, llm=proposer_from_config(cfg))
    refresh_statistics(session)  # dopo anche le allocazioni della riconciliazione
    return result, run


def run_engine(session: Session, cfg: TenantConfig, tenant: Tenant, day: date) -> DayResult:
    return run_day(session, cfg, tenant, day)


def compose_messages(session: Session, cfg: TenantConfig, tenant: Tenant):
    return generate(session, cfg, tenant)


def send_messages(session: Session, cfg: TenantConfig, tenant: Tenant, day: date,
                  sender: Sender, confirmed_by: str | None = None,
                  only: set[int] | None = None) -> DispatchResult:  # fmt: skip
    """`confirmed_by`: chi conferma un volume oltre il limite di sicurezza; `only`: solo
    queste azioni."""
    return Outbox(session, cfg, tenant, sender).dispatch(day, confirmed_by=confirmed_by,
                                                         only=only)  # fmt: skip


def delivery_outcomes(session: Session, cfg: TenantConfig, tenant: Tenant, day: date):
    """Esiti di consegna dal servizio reale (None se l'azienda, qui, invia a Mailpit)."""
    return sync_delivery(session, cfg, tenant, day)


def receive_replies(session: Session, day: date, sender: Sender) -> tuple[dict, list[ReplyResult]]:
    received = sync_mailpit(session, sender)
    session.flush()
    return dict(received), classify_all(session, day, sender)


# --- coda di riconciliazione -------------------------------------------------------------


@dataclass
class QueueItem:
    tx: BankTransaction
    result: ReconciliationResult
    customer: Customer | None
    proposals: list[tuple[Allocation, str, int]]  # allocazione, numero fattura, rata


def reconciliation_queue(session: Session, tenant: Tenant, until: date | None = None
                         ) -> list[QueueItem]:  # fmt: skip
    query = (
        select(BankTransaction, ReconciliationResult)
        .join(
            ReconciliationResult,
            (ReconciliationResult.tenant_id == BankTransaction.tenant_id)
            & (ReconciliationResult.bank_transaction_id == BankTransaction.id),
        )
        .where(
            BankTransaction.tenant_id == tenant.id,
            ReconciliationResult.outcome.in_(
                [ReconciliationOutcome.PROPOSED, ReconciliationOutcome.QUEUED]
            ),
        )
        .order_by(ReconciliationResult.outcome, BankTransaction.booking_date, BankTransaction.id)
    )
    if until is not None:
        query = query.where(BankTransaction.booking_date <= until)
    items = []
    for tx, res in session.execute(query).all():
        proposals = session.execute(
            select(Allocation, Invoice.number, Installment.seq)
            .join(Installment, Installment.id == Allocation.installment_id)
            .join(Invoice, Invoice.id == Installment.invoice_id)
            .where(
                Allocation.tenant_id == tenant.id,
                Allocation.bank_transaction_id == tx.id,
                Allocation.status == AllocationStatus.PROPOSED,
            )
            .order_by(Allocation.id)
        ).all()
        customer = session.get(Customer, res.customer_id) if res.customer_id else None
        items.append(QueueItem(tx, res, customer, [tuple(p) for p in proposals]))
    return items
