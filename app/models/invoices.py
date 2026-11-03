"""Documenti emessi (fatture e note di credito) e relative rate."""

from datetime import date
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, SmallInteger, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import (
    Base,
    SourceTracked,
    TenantScoped,
    check_in,
    tenant_fk,
    tenant_unique,
)
from app.models.enums import CREDIT_NOTE_TYPES, DueDateSource


class Invoice(SourceTracked, TenantScoped, Base):
    """Documento emesso dall'azienda: fattura, nota di credito, nota di debito...

    Un documento emesso non si modifica: le rettifiche passano da note di credito.
    """

    __tablename__ = "invoices"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("customer_id", "customers"),
        tenant_fk("related_invoice_id", "invoices"),
        tenant_fk("source_file_id", "source_files"),
        # Chiave di idempotenza dell'importazione. L'emittente è il tenant; il tipo
        # documento distingue numerazioni separate (es. sezionale note di credito).
        UniqueConstraint("tenant_id", "document_type", "number", "issue_date"),
        CheckConstraint("document_type ~ '^TD[0-9]{2}$'", name="document_type_format"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_format"),
        CheckConstraint("related_invoice_id <> id", name="not_self_related"),
    )

    customer_id: Mapped[int] = mapped_column(index=True)
    document_type: Mapped[str] = mapped_column(String(4))
    number: Mapped[str] = mapped_column(String(20))
    issue_date: Mapped[date] = mapped_column(Date)
    # ImportoTotaleDocumento, così come emesso. Il segno contabile dipende dal tipo
    # documento (le note di credito riducono il credito), non dal segno dell'importo.
    total_amount: Mapped[Decimal]
    currency: Mapped[str] = mapped_column(String(3), server_default="EUR")
    # Per note di credito/debito: documento rettificato (DatiFattureCollegate).
    related_invoice_id: Mapped[int | None] = mapped_column(index=True)
    # Riferimento come scritto nel documento: serve a collegarlo anche se la fattura
    # rettificata viene importata dopo.
    related_document_number: Mapped[str | None] = mapped_column(String(20))
    related_document_date: Mapped[date | None] = mapped_column(Date)

    installments: Mapped[list["Installment"]] = relationship(
        back_populates="invoice",
        foreign_keys="Installment.invoice_id",
        order_by="Installment.seq",
    )

    @property
    def is_credit_note(self) -> bool:
        return self.document_type in CREDIT_NOTE_TYPES


class Installment(SourceTracked, TenantScoped, Base):
    """Singola scadenza di una fattura. Lo stato "pagato" non si salva: si calcola
    dalle allocazioni confermate (vista v_installment_balance)."""

    __tablename__ = "installments"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("invoice_id", "invoices"),
        tenant_fk("source_file_id", "source_files"),
        UniqueConstraint("tenant_id", "invoice_id", "seq"),
        CheckConstraint("seq >= 1", name="seq_positive"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint(
            "(due_date IS NULL) = (due_date_source IS NULL)", name="due_date_with_source"
        ),
        check_in("due_date_source", DueDateSource),
        CheckConstraint("payment_method ~ '^MP[0-9]{2}$'", name="payment_method_format"),
        CheckConstraint("iban ~ '^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$'", name="iban_format"),
    )

    invoice_id: Mapped[int] = mapped_column(index=True)
    seq: Mapped[int] = mapped_column(SmallInteger)
    # Vuota finché non è nota: se manca nell'XML la calcola lo scadenzario (Fase 4).
    due_date: Mapped[date | None] = mapped_column(Date, index=True)
    due_date_source: Mapped[str | None] = mapped_column(String(10))
    amount: Mapped[Decimal]
    payment_method: Mapped[str | None] = mapped_column(String(4))  # MP05 bonifico, MP12 RiBa
    iban: Mapped[str | None] = mapped_column(String(34))

    invoice: Mapped[Invoice] = relationship(
        back_populates="installments", foreign_keys=[invoice_id]
    )
