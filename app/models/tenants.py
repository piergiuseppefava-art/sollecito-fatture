"""Aziende che usano il servizio e file di origine dei dati importati."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Identity,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantScoped, TimestampMixin, check_in, tenant_unique
from app.models.enums import SourceKind


class Tenant(TimestampMixin, Base):
    """Azienda cliente del servizio.

    Qui c'è solo l'identità (servono per collegare i dati e riconoscere le fatture
    emesse). Firma, dominio d'invio, IBAN, termini e regole di sollecito stanno in
    config/tenants/<slug>.yaml.
    """

    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("slug ~ '^[a-z0-9][a-z0-9_-]*$'", name="slug_format"),
        CheckConstraint("vat_country ~ '^[A-Z]{2}$'", name="vat_country_format"),
        UniqueConstraint("vat_country", "vat_number"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    slug: Mapped[str] = mapped_column(String(50), unique=True)
    legal_name: Mapped[str] = mapped_column(String(200))
    vat_country: Mapped[str] = mapped_column(String(2), server_default="IT")
    vat_number: Mapped[str] = mapped_column(String(28))


class SourceFile(TenantScoped, Base):
    """File importato: ogni riga importata punta qui per poterne spiegare l'origine."""

    __tablename__ = "source_files"
    __table_args__ = (
        tenant_unique(),
        check_in("kind", SourceKind),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        CheckConstraint("size_bytes >= 0", name="size_bytes_non_negative"),
        # Lo stesso file (stesso contenuto) si registra una sola volta per azienda.
        UniqueConstraint("tenant_id", "sha256"),
    )

    kind: Mapped[str] = mapped_column(String(30))
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
