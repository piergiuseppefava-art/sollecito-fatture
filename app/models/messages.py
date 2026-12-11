"""Messaggi inviati e ricevuti."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ARRAY, Boolean, CheckConstraint, DateTime, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Confidence, TenantScoped, check_in, tenant_fk, tenant_unique
from app.models.enums import MessageChannel, MessageDirection, MessageStatus


class Message(TenantScoped, Base):
    """Email o PEC, in uscita o in entrata.

    Il testo dei messaggi in entrata è dato NON fidato: si mostra e si classifica,
    ma non se ne seguono mai le istruzioni.
    """

    __tablename__ = "messages"
    __table_args__ = (
        tenant_unique(),
        tenant_fk("customer_id", "customers"),
        tenant_fk("contact_id", "contacts"),
        tenant_fk("dunning_case_id", "dunning_cases"),
        check_in("direction", MessageDirection),
        check_in("channel", MessageChannel),
        check_in("status", MessageStatus),
        CheckConstraint("classification_confidence BETWEEN 0 AND 1", name="confidence_range"),
        # Una risposta ricevuta due volte (webhook e lettura da Mailpit insieme) si salva una.
        Index(
            "uq_messages_inbound_message_id",
            "tenant_id",
            "internet_message_id",
            unique=True,
            postgresql_where=text("direction = 'inbound' AND internet_message_id IS NOT NULL"),
        ),
    )

    # Vuoto per una risposta in entrata non ancora collegata a un cliente.
    customer_id: Mapped[int | None] = mapped_column(index=True)
    contact_id: Mapped[int | None] = mapped_column(index=True)
    dunning_case_id: Mapped[int | None] = mapped_column(index=True)
    direction: Mapped[str] = mapped_column(String(10))
    channel: Mapped[str] = mapped_column(String(10), server_default=MessageChannel.EMAIL)
    status: Mapped[str] = mapped_column(String(20))
    from_address: Mapped[str | None] = mapped_column(String(320))
    to_addresses: Mapped[list[str]] = mapped_column(ARRAY(String(320)), server_default=text("'{}'"))
    cc_addresses: Mapped[list[str]] = mapped_column(ARRAY(String(320)), server_default=text("'{}'"))
    reply_to: Mapped[str | None] = mapped_column(String(320))
    subject: Mapped[str | None] = mapped_column(Text)
    body_text: Mapped[str | None] = mapped_column(Text)
    body_html: Mapped[str | None] = mapped_column(Text)
    provider_message_id: Mapped[str | None] = mapped_column(String(255), index=True)
    internet_message_id: Mapped[str | None] = mapped_column(String(998), index=True)
    in_reply_to: Mapped[str | None] = mapped_column(String(998))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    classification: Mapped[str | None] = mapped_column(String(40))
    classification_confidence: Mapped[Decimal | None] = mapped_column(Confidence)
    classification_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Uscita: fatture da allegare (numero e file d'origine), generate in Fase 8.
    attachments: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'"))
    # Uscita: come è stato composto (modello, lingua, apertura da LLM o fissa, controlli).
    generation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Testi, oggetto e indirizzi cancellati per la conservazione dei dati (app/privacy).
    anonymized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Entrata: mittente verificato dal servizio di ricezione (SPF, DKIM, DMARC); in produzione
    # senza verifica nessun effetto automatico (app/replies/sender_auth.py).
    sender_authenticated: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
