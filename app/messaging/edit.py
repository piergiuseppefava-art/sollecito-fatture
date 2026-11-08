"""Modifica a mano di un messaggio in bozza (Fase 10, dalla dashboard).

Si può cambiare tutto il testo e l'oggetto, ma prima di salvare il codice ricontrolla il
testo come quando lo compone (Fase 7): ogni importo e ogni data devono essere tra quelli
calcolati, ogni fattura, il totale e l'IBAN devono esserci. Se un controllo fallisce non si
salva nulla. Il testo originale resta nel registro eventi.
"""

import html

from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.messaging.checks import verify_message
from app.messaging.compose import Composer
from app.messaging.templates import load_language
from app.models import DunningAction, Event, Message, Tenant
from app.models.enums import ActorType, MessageStatus


class EditError(ValueError):
    pass


def edit_message(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    action: DunningAction,
    subject: str,
    body_text: str,
    who: str,
) -> Message:
    if not who or who in ("dunning", "composer", "classificatore"):
        raise EditError("serve il nome di chi modifica")
    if action.message_id is None:
        raise EditError(f"azione {action.id}: messaggio non ancora generato")
    msg = session.get(Message, action.message_id)
    if msg.status != MessageStatus.DRAFT:
        raise EditError(f"messaggio {msg.id} in stato {msg.status}: non modificabile")
    subject, body_text = subject.strip(), body_text.strip() + "\n"
    if not subject or not body_text.strip():
        raise EditError("oggetto e testo non possono essere vuoti")
    composed = Composer(session, cfg, tenant).build(action)
    lang = load_language(cfg.slug, msg.generation["lingua"])
    problems = verify_message(body_text, composed.expected, lang)
    if problems:
        raise EditError("controllo dei dati fallito: " + "; ".join(problems))
    before = {"oggetto": msg.subject, "testo": msg.body_text}
    msg.subject, msg.body_text = subject, body_text
    msg.body_html = (
        '<div style="font-family: Arial, sans-serif; white-space: pre-wrap">'
        f"{html.escape(body_text)}</div>"
    )
    msg.generation = dict(msg.generation or {}) | {"modificato_da": who}
    session.add(
        Event(
            tenant_id=tenant.id,
            actor_type=ActorType.USER,
            actor=who,
            event_type="message_edited",
            entity_type="message",
            entity_id=msg.id,
            customer_id=msg.customer_id,
            payload={"azione": action.id, "prima": before},
        )
    )
    session.flush()
    return msg
