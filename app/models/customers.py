"""Debitori dell'azienda e loro referenti."""

from sqlalchemy import Boolean, CheckConstraint, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import (
    Base,
    SourceTracked,
    TenantScoped,
    check_in,
    tenant_fk,
    tenant_unique,
)
from app.models.enums import ContactRole


class Customer(SourceTracked, TenantScoped, Base):
    """Cliente debitore. Chiave di abbinamento: P.IVA (paese + numero)."""

    __tablename__ = "customers"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("source_file_id", "source_files"),
        CheckConstraint(
            "(vat_country IS NULL) = (vat_number IS NULL)", name="vat_country_with_number"
        ),
        CheckConstraint("vat_country ~ '^[A-Z]{2}$'", name="vat_country_format"),
        CheckConstraint("num_nonnulls(vat_number, tax_code, erp_code) >= 1", name="has_identifier"),
        Index(
            "uq_customers_tenant_vat",
            "tenant_id",
            "vat_country",
            "vat_number",
            unique=True,
            postgresql_where=text("vat_number IS NOT NULL"),
        ),
        Index(
            "uq_customers_tenant_erp_code",
            "tenant_id",
            "erp_code",
            unique=True,
            postgresql_where=text("erp_code IS NOT NULL"),
        ),
    )

    legal_name: Mapped[str] = mapped_column(String(200))
    vat_country: Mapped[str | None] = mapped_column(String(2))
    vat_number: Mapped[str | None] = mapped_column(String(28))
    tax_code: Mapped[str | None] = mapped_column(String(16), index=True)
    erp_code: Mapped[str | None] = mapped_column(String(50))

    contacts: Mapped[list["Contact"]] = relationship(back_populates="customer")


class Contact(SourceTracked, TenantScoped, Base):
    """Referente del cliente. Dato personale (GDPR): conservare solo ciò che serve."""

    __tablename__ = "contacts"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("customer_id", "customers"),
        tenant_fk("source_file_id", "source_files"),
        check_in("role", ContactRole),
        CheckConstraint("email ~ '^[^@\\s]+@[^@\\s]+$'", name="email_format"),
        CheckConstraint("num_nonnulls(email, phone) >= 1", name="has_channel"),
    )

    customer_id: Mapped[int] = mapped_column(index=True)
    name: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(30))
    role: Mapped[str] = mapped_column(String(20), server_default=ContactRole.ADMINISTRATION)
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    customer: Mapped[Customer] = relationship(back_populates="contacts", foreign_keys=[customer_id])
