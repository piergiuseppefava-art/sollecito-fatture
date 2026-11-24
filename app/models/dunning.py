"""Pratiche di sollecito, blocchi e promesse di pagamento."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantScoped, check_in, tenant_fk, tenant_unique
from app.models.enums import (
    ActionKind,
    ActionStatus,
    CaseOutcome,
    CaseStatus,
    HoldReason,
    PromiseSource,
    PromiseStatus,
)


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
    # Giorno di lavoro del motore (in simulazione è la data simulata, non l'orologio).
    opened_on: Mapped[date | None] = mapped_column(Date)
    closed_on: Mapped[date | None] = mapped_column(Date)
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


class DunningAction(TenantScoped, Base):
    """Azione proposta dal motore: preavviso, sollecito o attività per una persona.

    Il motore non invia nulla: l'azione aspetta l'approvazione (se richiesta) e poi viene
    eseguita dalle fasi successive. Le rate e i residui li fissa il codice in
    `dunning_action_items` nel giorno della proposta.
    """

    __tablename__ = "dunning_actions"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("customer_id", "customers"),
        tenant_fk("dunning_case_id", "dunning_cases"),
        tenant_fk("message_id", "messages"),
        check_in("kind", ActionKind),
        check_in("status", ActionStatus),
        CheckConstraint("channel IS NULL OR channel IN ('email', 'pec')", name="channel"),
        CheckConstraint(
            "kind = 'task' OR (channel IS NOT NULL AND template IS NOT NULL)",
            name="message_has_channel",
        ),
        CheckConstraint("kind <> 'task' OR assign_to IS NOT NULL", name="task_has_assignee"),
        # Preavviso: mai in una pratica. Sollecito e attività: sempre. Avviso: con o senza.
        CheckConstraint("kind <> 'reminder' OR dunning_case_id IS NULL", name="reminder_no_case"),
        CheckConstraint(
            "kind NOT IN ('message', 'task') OR dunning_case_id IS NOT NULL",
            name="dunning_in_case",
        ),
        CheckConstraint("total > 0", name="total_positive"),
        CheckConstraint(
            "status = 'pending_approval' OR (decided_by IS NOT NULL AND decided_on IS NOT NULL)",
            name="decision_has_author",
        ),
        CheckConstraint(
            "status = 'pending_approval' OR NOT requires_approval OR decided_by <> 'dunning' "
            "OR status = 'superseded'",
            name="approval_by_person",
        ),
        # Al massimo un'azione in attesa di approvazione per pratica.
        Index(
            "uq_dunning_actions_pending_per_case",
            "tenant_id",
            "dunning_case_id",
            unique=True,
            postgresql_where=text("status = 'pending_approval'"),
        ),
        # Chiave di idempotenza dei solleciti (RNF-02): una sola azione valida per pratica,
        # livello e giorno.
        Index(
            "uq_dunning_actions_message_per_case_level_day",
            "tenant_id",
            "dunning_case_id",
            "level",
            "planned_on",
            unique=True,
            postgresql_where=text("kind = 'message' AND status IN ('approved', 'done')"),
        ),
    )

    customer_id: Mapped[int] = mapped_column(index=True)
    dunning_case_id: Mapped[int | None] = mapped_column(index=True)  # vuoto per il preavviso
    kind: Mapped[str] = mapped_column(String(10))
    # Nome del livello come in config/tenants/<slug>.yaml (es. sollecito_1, telefonata).
    level: Mapped[str] = mapped_column(String(50))
    repeat: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    channel: Mapped[str | None] = mapped_column(String(10))
    template: Mapped[str | None] = mapped_column(String(50))
    assign_to: Mapped[str | None] = mapped_column(String(100))
    planned_on: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    requires_approval: Mapped[bool] = mapped_column(Boolean)
    issues: Mapped[list[str]] = mapped_column(ARRAY(String(40)), server_default=text("'{}'"))
    total: Mapped[Decimal]
    decided_on: Mapped[date | None] = mapped_column(Date)  # data da cui contano i giorni
    decided_by: Mapped[str | None] = mapped_column(String(100))
    decision_note: Mapped[str | None] = mapped_column(Text)
    retry_after: Mapped[date | None] = mapped_column(Date)  # scartata: non riproporre prima
    message_id: Mapped[int | None] = mapped_column(index=True)  # messaggio generato (Fase 7-8)


class DunningActionItem(TenantScoped, Base):
    """Rata citata da un'azione, con residuo e ritardo calcolati dal codice quel giorno."""

    __tablename__ = "dunning_action_items"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("action_id", "dunning_actions"),
        tenant_fk("installment_id", "installments"),
        UniqueConstraint("tenant_id", "action_id", "installment_id"),
        CheckConstraint("residual > 0", name="residual_positive"),
    )

    action_id: Mapped[int] = mapped_column(index=True)
    installment_id: Mapped[int] = mapped_column(index=True)
    due_date: Mapped[date] = mapped_column(Date)
    residual: Mapped[Decimal]
    days_overdue: Mapped[int] = mapped_column(Integer)  # negativo per il preavviso
