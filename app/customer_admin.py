"""Decisioni di una persona sulla scheda cliente (Fase 10): note e referenti; note sulle fatture.

Le note sono eventi (`customer_note`): il registro è in sola aggiunta, una nota non si
modifica né si cancella. I referenti si aggiungono, si disattivano (mai cancellati: i
messaggi già inviati li citano) e si sceglie il principale per ruolo.
"""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Contact, Customer, Event, Invoice, Tenant
from app.models.enums import ActorType, ContactRole

SYSTEM_ACTORS = {"dunning", "composer", "classificatore", "outbox", "inbound"}
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AdminError(ValueError):
    pass


def _check(who: str) -> None:
    if not who or not who.strip() or who in SYSTEM_ACTORS:
        raise AdminError("serve il nome di chi decide")


def _event(session, tenant, who, event_type, entity_type, entity_id, customer_id, reason=None,
           payload=None) -> None:  # fmt: skip
    session.add(
        Event(
            tenant_id=tenant.id,
            actor_type=ActorType.USER,
            actor=who,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            customer_id=customer_id,
            reason=reason,
            payload=payload or {},
        )
    )
    session.flush()


def add_note(session: Session, tenant: Tenant, customer: Customer, who: str, text: str) -> None:
    _check(who)
    if not text.strip():
        raise AdminError("la nota è vuota")
    _event(session, tenant, who, "customer_note", "customer", customer.id, customer.id,
           text.strip()[:2000])  # fmt: skip


def add_invoice_note(session: Session, tenant: Tenant, invoice: Invoice, who: str,
                     text: str) -> None:  # fmt: skip
    """Nota su una fattura: evento `invoice_note` (in sola aggiunta, come le note cliente)."""
    _check(who)
    if not text.strip():
        raise AdminError("la nota è vuota")
    if invoice.tenant_id != tenant.id:
        raise AdminError("fattura non trovata")
    _event(session, tenant, who, "invoice_note", "invoice", invoice.id, invoice.customer_id,
           text.strip()[:2000])  # fmt: skip


def notes(session: Session, tenant: Tenant, customer: Customer) -> list[Event]:
    return list(
        session.scalars(
            select(Event)
            .where(
                Event.tenant_id == tenant.id,
                Event.customer_id == customer.id,
                Event.event_type == "customer_note",
            )
            .order_by(Event.id.desc())
        )
    )


def add_contact(
    session: Session,
    tenant: Tenant,
    customer: Customer,
    who: str,
    email: str,
    role: str = ContactRole.ADMINISTRATION,
    name: str | None = None,
    primary: bool = False,
) -> Contact:
    _check(who)
    email = email.strip().lower()
    if not _EMAIL.match(email):
        raise AdminError(f"indirizzo non valido: {email!r}")
    if role not in {r.value for r in ContactRole}:
        raise AdminError(f"ruolo non valido: {role}")
    contact = session.scalar(
        select(Contact).where(
            Contact.tenant_id == tenant.id,
            Contact.customer_id == customer.id,
            Contact.role == role,
            Contact.email == email,
        )
    )
    if contact is None:
        contact = Contact(tenant_id=tenant.id, customer_id=customer.id, email=email, role=role,
                          name=(name or "").strip() or None)  # fmt: skip
        session.add(contact)
    contact.active = True
    session.flush()
    if primary:
        set_primary(session, tenant, contact, who, log=False)
    _event(session, tenant, who, "contact_added", "contact", contact.id, customer.id,
           payload={"email": email, "ruolo": role, "principale": primary})  # fmt: skip
    return contact


def set_active(session: Session, tenant: Tenant, contact: Contact, who: str, active: bool) -> None:
    _check(who)
    if contact.tenant_id != tenant.id:
        raise AdminError("referente di un'altra azienda")
    contact.active = active
    if not active:
        contact.is_primary = False
    kind = "contact_activated" if active else "contact_deactivated"
    _event(session, tenant, who, kind, "contact", contact.id, contact.customer_id,
           payload={"email": contact.email})  # fmt: skip


def set_primary(session: Session, tenant: Tenant, contact: Contact, who: str,
                log: bool = True) -> None:  # fmt: skip
    _check(who)
    if contact.tenant_id != tenant.id:
        raise AdminError("referente di un'altra azienda")
    for other in session.scalars(
        select(Contact).where(
            Contact.tenant_id == tenant.id,
            Contact.customer_id == contact.customer_id,
            Contact.role == contact.role,
        )
    ):
        other.is_primary = other.id == contact.id
    contact.active = True
    session.flush()
    if log:
        _event(session, tenant, who, "contact_primary", "contact", contact.id,
               contact.customer_id, payload={"email": contact.email})  # fmt: skip
