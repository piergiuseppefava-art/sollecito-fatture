"""Movimenti dell'estratto conto e allocazioni dei pagamenti alle rate."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import (
    Base,
    Confidence,
    SourceTracked,
    TenantScoped,
    check_in,
    tenant_fk,
    tenant_unique,
)
from app.models.enums import AllocationMethod, AllocationStatus
from app.models.invoices import Installment


class BankTransaction(SourceTracked, TenantScoped, Base):
    """Movimento dell'estratto conto. Importo con segno: gli accrediti sono positivi,
    gli addebiti (es. RiBa tornata insoluta) negativi."""

    __tablename__ = "bank_transactions"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("source_file_id", "source_files"),
        # Chiave calcolata dall'importatore: reimportare lo stesso movimento non lo duplica.
        UniqueConstraint("tenant_id", "dedup_key"),
        CheckConstraint("amount <> 0", name="amount_non_zero"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_format"),
    )

    account_iban: Mapped[str] = mapped_column(String(34))  # conto dell'azienda
    booking_date: Mapped[date] = mapped_column(Date, index=True)
    value_date: Mapped[date | None] = mapped_column(Date)
    amount: Mapped[Decimal]
    currency: Mapped[str] = mapped_column(String(3), server_default="EUR")
    operation: Mapped[str | None] = mapped_column(String(200))  # tipo operazione della banca
    description: Mapped[str | None] = mapped_column(Text)  # causale
    payer_name: Mapped[str | None] = mapped_column(String(200))  # ordinante
    payer_iban: Mapped[str | None] = mapped_column(String(34), index=True)
    bank_reference: Mapped[str | None] = mapped_column(String(100))
    # Operazione di una distinta divisa (camt.053): riferimento del movimento originale.
    batch_reference: Mapped[str | None] = mapped_column(String(100))
    dedup_key: Mapped[str] = mapped_column(String(64))


class Allocation(TenantScoped, Base):
    """Quanto di un pagamento va a quale rata.

    L'origine è un movimento bancario oppure una nota di credito (mai entrambi).
    Solo le allocazioni confermate riducono il residuo; quelle proposte bloccano il
    sollecito finché una persona (o una regola sicura) non le conferma. Un'allocazione
    confermata non si cancella: si annulla (es. RiBa insoluta) e resta nello storico.
    I trigger del database impediscono di allocare più del dovuto o del disponibile.
    """

    __tablename__ = "allocations"
    __table_args__ = (
        tenant_unique(),
        # La vista dei residui somma le allocazioni di una rata: con l'isolamento per azienda
        # (row level security) senza questo indice PostgreSQL scorre tutta l'azienda per rata.
        Index("ix_allocations_tenant_id_installment_id", "tenant_id", "installment_id"),
        tenant_fk("installment_id", "installments"),
        tenant_fk("bank_transaction_id", "bank_transactions"),
        tenant_fk("credit_note_id", "invoices"),
        CheckConstraint(
            "num_nonnulls(bank_transaction_id, credit_note_id) = 1", name="single_source"
        ),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence_range"),
        check_in("status", AllocationStatus),
        check_in("method", AllocationMethod),
        CheckConstraint(
            "status <> 'confirmed' OR confirmed_at IS NOT NULL", name="confirmed_has_timestamp"
        ),
        CheckConstraint(
            "status <> 'cancelled' OR (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)",
            name="cancelled_has_reason",
        ),
    )

    installment_id: Mapped[int] = mapped_column(index=True)
    bank_transaction_id: Mapped[int | None] = mapped_column(index=True)
    credit_note_id: Mapped[int | None] = mapped_column(index=True)
    amount: Mapped[Decimal]
    status: Mapped[str] = mapped_column(String(10), server_default=AllocationStatus.PROPOSED)
    method: Mapped[str] = mapped_column(String(20))
    confidence: Mapped[Decimal | None] = mapped_column(Confidence)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by: Mapped[str | None] = mapped_column(String(100))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by: Mapped[str | None] = mapped_column(String(100))
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    proposed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    installment: Mapped[Installment] = relationship(foreign_keys=[installment_id])
