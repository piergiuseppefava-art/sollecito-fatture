"""Pratiche di sollecito, blocchi e promesse di pagamento."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, Index, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantScoped, check_in, tenant_fk, tenant_unique
from app.models.enums import CaseOutcome, CaseStatus, HoldReason, PromiseSource, PromiseStatus


class DunningCase(TenantScoped, Base):
    """Pratica di sollecito per cliente: raggruppa tutte le sue rate scadute."""

    __tablename__ = "dunning_cases"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("customer_id", "customers"),
        check_in("status", CaseStatus),
        check_in("outcome", CaseOutcome),
        CheckConstraint(
            "(status = 'closed') = (closed_at IS NOT NULL)", name="closed_has_timestamp"
        ),
        CheckConstraint("status = 'closed' OR outcome IS NULL", name="outcome_only_when_closed"),
        # Al massimo una pratica aperta per cliente.
        Index(
            "uq_dunning_cases_open_per_customer",
            "tenant_id",
            "customer_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
    )

    customer_id: Mapped[int] = mapped_column(index=True)
    status: Mapped[str] = mapped_column(String(10), server_default=CaseStatus.OPEN)
    # Nomi dei livelli e delle azioni definiti in config/tenants/<slug>.yaml.
    current_level: Mapped[str | None] = mapped_column(String(50))
    next_action: Mapped[str | None] = mapped_column(String(50))
    next_action_on: Mapped[date | None] = mapped_column(Date, index=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(String(20))


class Hold(TenantScoped, Base):
    """Blocco del sollecito su un cliente intero o su una sola fattura."""

    __tablename__ = "holds"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("customer_id", "customers"),
        tenant_fk("invoice_id", "invoices"),
        check_in("reason", HoldReason),
        CheckConstraint("expires_on IS NULL OR expires_on >= starts_on", name="valid_period"),
        CheckConstraint(
            "(released_at IS NULL) = (released_by IS NULL)", name="released_with_author"
        ),
    )

    customer_id: Mapped[int] = mapped_column(index=True)
    invoice_id: Mapped[int | None] = mapped_column(index=True)  # vuoto = tutto il cliente
    reason: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(Text)
    starts_on: Mapped[date] = mapped_column(Date, server_default=func.current_date())
    expires_on: Mapped[date | None] = mapped_column(Date)  # vuoto = fino a revoca
    created_by: Mapped[str] = mapped_column(String(100))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_by: Mapped[str | None] = mapped_column(String(100))


class Promise(TenantScoped, Base):
    """Promessa di pagamento: sospende il sollecito fino alla data promessa."""

    __tablename__ = "promises"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("customer_id", "customers"),
        tenant_fk("dunning_case_id", "dunning_cases"),
        tenant_fk("message_id", "messages"),
        check_in("source", PromiseSource),
        check_in("status", PromiseStatus),
        CheckConstraint("amount > 0", name="amount_positive"),
    )

    customer_id: Mapped[int] = mapped_column(index=True)
    dunning_case_id: Mapped[int | None] = mapped_column(index=True)
    message_id: Mapped[int | None] = mapped_column(index=True)  # risposta da cui è estratta
    # Data e importo sono sempre normalizzati e validati dal codice, mai presi dall'LLM.
    promised_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal | None]
    source: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10), server_default=PromiseStatus.OPEN)
    created_by: Mapped[str] = mapped_column(String(100))
