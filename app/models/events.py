"""Registro di audit di ogni azione del sistema e delle persone."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, check_in, tenant_fk
from app.models.enums import ActorType


class Event(Base):
    """Evento di audit. Solo inserimento: un trigger impedisce UPDATE e DELETE.

    Nel payload vanno identificativi e valori di decisione, non dati personali
    superflui (es. testo delle email): così il registro resta conservabile.
    """

    __tablename__ = "events"
    __table_args__ = (
        tenant_fk("customer_id", "customers"),
        check_in("actor_type", ActorType),
        Index("ix_events_entity", "tenant_id", "entity_type", "entity_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), index=True
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    actor_type: Mapped[str] = mapped_column(String(10))
    actor: Mapped[str] = mapped_column(String(100))  # utente o componente del sistema
    event_type: Mapped[str] = mapped_column(String(100), index=True)
    entity_type: Mapped[str | None] = mapped_column(String(50))
    entity_id: Mapped[int | None]
    customer_id: Mapped[int | None] = mapped_column(index=True)
    reason: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
