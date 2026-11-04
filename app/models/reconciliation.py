"""Riconciliazione: IBAN imparati per cliente ed esito per ogni movimento bancario."""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, SmallInteger, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantScoped, check_in, tenant_fk, tenant_unique
from app.models.enums import BankAccountStatus, ReconciliationOutcome, TransactionCategory


class CustomerBankAccount(TenantScoped, Base):
    """IBAN da cui un cliente paga, imparato dagli abbinamenti o indicato da una persona.

    Un IBAN può appartenere a più clienti (es. una holding che paga per le società del
    gruppo): in quel caso da solo non basta a riconoscere il cliente.
    Solo gli IBAN confermati servono a riconoscere il cliente; quelli suggeriti aspettano
    una persona.
    """

    __tablename__ = "customer_bank_accounts"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("customer_id", "customers"),
        tenant_fk("learned_from_transaction_id", "bank_transactions"),
        UniqueConstraint("tenant_id", "customer_id", "iban"),
        CheckConstraint("iban ~ '^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$'", name="iban_format"),
        check_in("status", BankAccountStatus),
        CheckConstraint(
            "status = 'suggested' OR (decided_at IS NOT NULL AND decided_by IS NOT NULL)",
            name="decision_has_author",
        ),
    )

    customer_id: Mapped[int] = mapped_column(index=True)
    iban: Mapped[str] = mapped_column(String(34), index=True)
    status: Mapped[str] = mapped_column(String(10))
    learned_from_transaction_id: Mapped[int | None]
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(100))
    note: Mapped[str | None] = mapped_column(Text)


class ReconciliationResult(TenantScoped, Base):
    """Esito della riconciliazione di un movimento: una riga per movimento.

    Gli importi pagati non stanno qui ma nelle allocazioni (il residuo di rate e movimenti
    si calcola sempre da quelle). Qui c'è come è stato deciso: tipo di movimento, cliente
    riconosciuto, livello e regola, motivo della coda, collegamento con un altro movimento
    (insoluto -> accredito RiBa, restituzione -> pagamento doppio).
    """

    __tablename__ = "reconciliation_results"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("bank_transaction_id", "bank_transactions"),
        tenant_fk("customer_id", "customers"),
        tenant_fk("related_transaction_id", "bank_transactions"),
        UniqueConstraint("tenant_id", "bank_transaction_id"),
        check_in("category", TransactionCategory),
        check_in("outcome", ReconciliationOutcome),
        CheckConstraint("level BETWEEN 0 AND 5", name="level_range"),
        CheckConstraint(
            "related_transaction_id IS NULL OR related_transaction_id <> bank_transaction_id",
            name="not_self_related",
        ),
    )

    bank_transaction_id: Mapped[int]
    category: Mapped[str] = mapped_column(String(20))
    customer_id: Mapped[int | None] = mapped_column(index=True)
    # Come è stato riconosciuto il cliente: iban, nome, nome_troncato, fattura, persona.
    customer_match: Mapped[str | None] = mapped_column(String(20))
    outcome: Mapped[str] = mapped_column(String(10), index=True)
    level: Mapped[int] = mapped_column(SmallInteger)  # 0 regole, 1-4 livelli, 5 coda
    rule: Mapped[str] = mapped_column(String(40))  # regola che ha deciso (per le metriche)
    reason: Mapped[str | None] = mapped_column(Text)  # spiegazione / motivo della coda
    related_transaction_id: Mapped[int | None]
    decided_by: Mapped[str] = mapped_column(String(100))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
