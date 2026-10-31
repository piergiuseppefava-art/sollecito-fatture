"""Base dichiarativa e convenzioni comuni a tutte le tabelle.

Convenzioni:
- ogni tabella ha `tenant_id` e un vincolo UNIQUE (tenant_id, id), così le altre
  tabelle possono riferirla con FK composte (tenant_id, x_id): il database stesso
  impedisce di collegare righe di aziende diverse;
- le FK usano ON DELETE RESTRICT: dati contabili e storico non si cancellano a cascata;
- gli importi sono NUMERIC(14,2) mappati su Decimal, mai float;
- i codici di stato sono VARCHAR con CHECK (più semplici da migrare degli enum nativi).
"""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    MetaData,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

Money = Numeric(14, 2, asdecimal=True)
Confidence = Numeric(4, 3, asdecimal=True)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {Decimal: Money, int: BigInteger}


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TenantScoped(TimestampMixin):
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), index=True
    )


def tenant_unique() -> UniqueConstraint:
    """UNIQUE (tenant_id, id): destinazione delle FK composte."""
    return UniqueConstraint("tenant_id", "id")


def tenant_fk(column: str, target_table: str) -> ForeignKeyConstraint:
    """FK composta (tenant_id, column) -> target_table(tenant_id, id)."""
    return ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{target_table}.tenant_id", f"{target_table}.id"],
        ondelete="RESTRICT",
    )


def check_in(column: str, enum: type[StrEnum], name: str | None = None) -> CheckConstraint:
    values = ", ".join(f"'{member.value}'" for member in enum)
    return CheckConstraint(f"{column} IN ({values})", name=name or column)


class SourceTracked:
    """Riferimento al file e alla riga/blocco di origine di un dato importato.

    Richiede tenant_fk("source_file_id", "source_files") in __table_args__.
    Vuoto per i dati inseriti a mano (chi li ha inseriti è registrato in events).
    """

    source_file_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    source_ref: Mapped[str | None] = mapped_column(String(100))
