"""Anomalie rilevate durante l'importazione dei file."""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantScoped, check_in, tenant_fk, tenant_unique
from app.models.enums import IssueSeverity


class ImportIssue(TenantScoped, Base):
    """Anomalia trovata in un file importato (es. rate dell'XML che non quadrano).

    Serve per ciò che esiste solo nel file e non si ricostruisce dal database. I controlli
    sullo stato attuale dei dati (es. cliente senza email) li calcola il report.
    L'impronta rende idempotente la registrazione: reimportare non duplica le anomalie.
    """

    __tablename__ = "import_issues"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("source_file_id", "source_files"),
        tenant_fk("customer_id", "customers"),
        check_in("severity", IssueSeverity),
        CheckConstraint("fingerprint ~ '^[0-9a-f]{64}$'", name="fingerprint_format"),
        CheckConstraint(
            "(resolved_at IS NULL) = (resolved_by IS NULL)", name="resolved_with_author"
        ),
        UniqueConstraint("tenant_id", "fingerprint"),
    )

    source_file_id: Mapped[int | None] = mapped_column(index=True)
    source_ref: Mapped[str | None] = mapped_column(String(100))
    severity: Mapped[str] = mapped_column(String(10))
    code: Mapped[str] = mapped_column(String(50), index=True)
    entity_type: Mapped[str | None] = mapped_column(String(50))
    entity_id: Mapped[int | None]
    customer_id: Mapped[int | None] = mapped_column(index=True)
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    fingerprint: Mapped[str] = mapped_column(String(64))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[str | None] = mapped_column(String(100))
