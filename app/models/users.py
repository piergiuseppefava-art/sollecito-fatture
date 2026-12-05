"""Persone che usano l'interfaccia web e loro sessioni di accesso.

La password non si salva: solo l'impronta scrypt (`web/auth.py`). Della sessione si salva
solo l'impronta SHA-256 del codice che sta nel cookie: chi legge il database non può
impersonare nessuno. Una sessione si chiude cancellandone la riga.
"""

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantScoped, check_in, tenant_fk, tenant_unique
from app.models.enums import UserRole


class User(TenantScoped, Base):
    """Utente dell'interfaccia: appartiene a una sola azienda."""

    __tablename__ = "users"
    __table_args__ = (
        tenant_unique(),
        check_in("role", UserRole),
        CheckConstraint("email ~ '^[^@\\s]+@[^@\\s]+$'", name="email_format"),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        # L'email è il nome di accesso: una sola persona per indirizzo, in tutto il servizio.
        Index("uq_users_email", "email", unique=True),
    )

    email: Mapped[str] = mapped_column(String(320))
    full_name: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(20))
    password_hash: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WebSession(TenantScoped, Base):
    """Accesso aperto da un browser: scade da solo, si chiude con «Esci»."""

    __tablename__ = "web_sessions"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("user_id", "users"),
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_hash_format"),
        Index("uq_web_sessions_token_hash", "token_hash", unique=True),
    )

    user_id: Mapped[int] = mapped_column(index=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    csrf_token: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
