"""Decisioni di una persona sulle risposte dei clienti (Fase 9): la coda manuale.

Chiudere una risposta gestita, rimetterla da classificare, collegarla a un cliente,
confermare o rifiutare un nuovo contatto proposto. Ogni decisione lascia un evento con il
nome di chi decide. Le azioni automatiche dopo la classificazione sono in `actions.py`.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dunning.engine import ACTOR as ENGINE_ACTOR
from app.models import (
    Contact,
    Customer,
    Event,
    Message,
    Tenant,
)
from app.models.enums import (
    ActorType,
    ContactRole,
    MessageDirection,
    MessageStatus,
)
from app.replies.actions import ACTOR

# --- decisioni di una persona ------------------------------------------------------------


class ReplyError(ValueError):
    pass


def _reply(session: Session, tenant: Tenant, message_id: int) -> Message:
    msg = session.scalar(
        select(Message).where(
            Message.tenant_id == tenant.id,
            Message.id == message_id,
            Message.direction == MessageDirection.INBOUND,
        )
    )
    if msg is None:
        raise ReplyError(f"risposta {message_id} non trovata")
    return msg


def _person_event(session, tenant, who, event_type, entity_type, entity_id, customer_id,
                  reason, payload) -> None:  # fmt: skip
    if not who or who in (ACTOR, ENGINE_ACTOR):
        raise ReplyError("serve il nome di chi decide")
    session.add(
        Event(tenant_id=tenant.id, actor_type=ActorType.USER, actor=who, event_type=event_type,
              entity_type=entity_type, entity_id=entity_id, customer_id=customer_id,
              reason=reason, payload=payload)
    )  # fmt: skip


def close_reply(session: Session, tenant: Tenant, message_id: int, who: str,
                note: str = "") -> Message:  # fmt: skip
    """Una persona ha gestito la risposta in coda: esce dalla coda."""
    msg = _reply(session, tenant, message_id)
    if msg.status not in (MessageStatus.TO_REVIEW, MessageStatus.CLASSIFIED):
        raise ReplyError(f"risposta {message_id} in stato {msg.status}")
    _person_event(session, tenant, who, "reply_reviewed", "message", msg.id, msg.customer_id,
                  note or None, {"stato_precedente": msg.status})  # fmt: skip
    msg.status = MessageStatus.REVIEWED
    session.flush()
    return msg


def reset_reply(session: Session, tenant: Tenant, message_id: int, who: str) -> Message:
    """Rimette la risposta da classificare (es. dopo averla collegata a un cliente).
    Blocchi e promesse già creati restano: si revocano con i comandi dei solleciti."""
    msg = _reply(session, tenant, message_id)
    _person_event(session, tenant, who, "reply_reset", "message", msg.id, msg.customer_id,
                  None, {"stato_precedente": msg.status})  # fmt: skip
    msg.status = MessageStatus.RECEIVED
    session.flush()
    return msg


def link_reply(session: Session, tenant: Tenant, message_id: int, customer: Customer,
               who: str) -> Message:  # fmt: skip
    """Collega a un cliente una risposta arrivata da un mittente sconosciuto."""
    msg = _reply(session, tenant, message_id)
    if msg.customer_id is not None:
        raise ReplyError(f"risposta {message_id} già collegata al cliente {msg.customer_id}")
    msg.customer_id = customer.id
    _person_event(session, tenant, who, "reply_linked", "message", msg.id, customer.id, None,
                  {})  # fmt: skip
    msg.status = MessageStatus.RECEIVED
    session.flush()
    return msg


def confirm_contact(session: Session, tenant: Tenant, message_id: int, who: str,
                    deactivate_sender: bool = True) -> Contact:  # fmt: skip
    """Conferma il nuovo indirizzo proposto: nuovo referente amministrativo principale; il
    referente che ha risposto (se è del cliente) viene disattivato."""
    msg = _reply(session, tenant, message_id)
    proposal = (msg.classification_data or {}).get("nuovo_contatto")
    if msg.customer_id is None or not proposal:
        raise ReplyError(f"risposta {message_id}: nessun nuovo contatto proposto")
    contact = session.scalar(
        select(Contact).where(
            Contact.tenant_id == tenant.id,
            Contact.customer_id == msg.customer_id,
            Contact.role == ContactRole.ADMINISTRATION,
            Contact.email == proposal,
        )
    )
    if contact is None:
        contact = Contact(tenant_id=tenant.id, customer_id=msg.customer_id, email=proposal,
                          role=ContactRole.ADMINISTRATION)  # fmt: skip
        session.add(contact)
    contact.active, contact.is_primary = True, True
    others = session.scalars(
        select(Contact).where(
            Contact.tenant_id == tenant.id,
            Contact.customer_id == msg.customer_id,
            Contact.role == ContactRole.ADMINISTRATION,
            Contact.email != proposal,
        )
    ).all()
    for c in others:
        c.is_primary = False
        if deactivate_sender and c.email == (msg.from_address or "").lower():
            c.active = False
    session.flush()
    _person_event(session, tenant, who, "contact_confirmed", "contact", contact.id,
                  msg.customer_id, None, {"messaggio": msg.id,
                  "disattivato": msg.from_address if deactivate_sender else None})  # fmt: skip
    msg.status = MessageStatus.REVIEWED
    session.flush()
    return contact


def reject_contact(session: Session, tenant: Tenant, message_id: int, who: str) -> Message:
    msg = _reply(session, tenant, message_id)
    if not (msg.classification_data or {}).get("nuovo_contatto"):
        raise ReplyError(f"risposta {message_id}: nessun nuovo contatto proposto")
    _person_event(session, tenant, who, "contact_rejected", "message", msg.id, msg.customer_id,
                  None, {"proposto": msg.classification_data["nuovo_contatto"]})  # fmt: skip
    msg.status = MessageStatus.REVIEWED
    session.flush()
    return msg


def review_queue(session: Session, tenant: Tenant) -> list[Message]:
    return list(
        session.scalars(
            select(Message)
            .where(
                Message.tenant_id == tenant.id,
                Message.direction == MessageDirection.INBOUND,
                Message.status == MessageStatus.TO_REVIEW,
            )
            .order_by(Message.id)
        )
    )


def add_sender_as_contact(session: Session, tenant: Tenant, message_id: int, who: str,
                          role: str = ContactRole.OTHER) -> Contact:  # fmt: skip
    """Il mittente di una risposta è del cliente: diventa un suo referente attivo, così le sue
    risposte agiscono da sole. Ruolo `other` per default: non riceve i solleciti (quelli vanno
    all'amministrazione). La risposta resta in coda: «classifica di nuovo» per farla agire."""
    msg = _reply(session, tenant, message_id)
    if msg.customer_id is None:
        raise ReplyError(f"risposta {message_id}: prima va collegata a un cliente")
    if not msg.from_address:
        raise ReplyError(f"risposta {message_id}: mittente sconosciuto")
    if role not in (ContactRole.ADMINISTRATION, ContactRole.OTHER):
        raise ReplyError("ruolo: administration oppure other")
    email = msg.from_address.lower()
    contact = session.scalar(
        select(Contact).where(
            Contact.tenant_id == tenant.id,
            Contact.customer_id == msg.customer_id,
            Contact.email == email,
        )
    )
    if contact is None:
        contact = Contact(tenant_id=tenant.id, customer_id=msg.customer_id, email=email,
                          role=role, is_primary=False)  # fmt: skip
        session.add(contact)
    contact.active = True
    session.flush()
    _person_event(session, tenant, who, "contact_added_from_reply", "contact", contact.id,
                  msg.customer_id, None, {"messaggio": msg.id, "ruolo": contact.role})  # fmt: skip
    msg.contact_id = contact.id
    session.flush()
    return contact
