"""Modifica a mano di un messaggio in bozza (Fase 10, dalla dashboard).

Si può cambiare tutto il testo e l'oggetto, ma prima di salvare il codice ricontrolla il
testo come quando lo compone (Fase 7): ogni importo e ogni data devono essere tra quelli
calcolati, ogni fattura, il totale e l'IBAN devono esserci. Se un controllo fallisce non si
salva nulla. Il testo originale resta nel registro eventi.

Nel testo si possono scrivere variabili (`{importo}`, `{iban}`...): le sostituisce il codice
con i valori calcolati prima del controllo. L'anteprima usa la stessa funzione del salvataggio.
"""

import html
import re
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.messaging.checks import verify_message
from app.messaging.compose import Composer, _paragraphs, _tidy
from app.messaging.templates import load_language
from app.models import Customer, DunningAction, Event, Message, Tenant
from app.models.enums import ActionKind, ActorType, MessageStatus


class EditError(ValueError):
    pass


VARIABLES = {
    "cliente": "Nome del cliente",
    "fatture": "Numeri delle fatture",
    "importo": "Totale dovuto",
    "scadenza": "Prima scadenza",
    "giorni_ritardo": "Giorni di ritardo",
    "iban": "IBAN per il pagamento",
}
_VAR = re.compile(r"\{(" + "|".join(VARIABLES) + r")\}")


@dataclass
class Draft:
    """Testo di un sollecito pronto da controllare: variabili sostituite dal codice."""

    subject: str
    body_text: str
    body_html: str
    problems: list[str]
    values: dict[str, str]  # valore di ogni variabile, calcolato dal codice


def variable_values(composer: Composer, action: DunningAction, lang) -> dict[str, str]:
    """I valori delle variabili: li calcola sempre il codice, mai chi scrive né l'LLM."""
    customer = composer.session.get(Customer, action.customer_id)
    rows = composer.rows(action)
    total = sum((r.residual for r in rows), Decimal("0.00"))
    numbers = list(dict.fromkeys(r.number for r in rows))
    first_due = min((r.due_date for r in rows), default=None)
    late = max((r.days_overdue for r in rows), default=0)
    return {
        "cliente": customer.legal_name,
        "fatture": ", ".join(numbers),
        "importo": lang.amount(total),
        "scadenza": lang.date(first_due) if first_due else "",
        "giorni_ritardo": str(max(late, 0)),
        "iban": composer.account.iban,
    }


def fill_variables(text: str, values: dict[str, str]) -> str:
    return _VAR.sub(lambda m: values[m.group(1)], text)


def text_html(body_text: str, table: tuple[str, str] | None = None) -> str:
    """Versione HTML di un testo scritto a mano, a paragrafi come quella composta. `table`:
    (tabella in testo, tabella in HTML) del codice: se il testo la contiene ancora uguale,
    nell'HTML torna la tabella vera."""
    if table and table[0] and table[0] in body_text:
        before, _, after = body_text.partition(table[0])
        return "\n".join(x for x in (_paragraphs(html.escape(before)), table[1],
                                      _paragraphs(html.escape(after))) if x)  # fmt: skip
    return _paragraphs(html.escape(body_text))


def _tables(composer: Composer, action: DunningAction, lang) -> tuple[str, str]:
    rows = composer.rows(action)
    total = sum((r.residual for r in rows), Decimal("0.00"))
    reminder = action.kind == ActionKind.REMINDER
    text = _tidy(composer.table_text(lang, rows, total, reminder)).strip()
    return text, composer.table_html(lang, rows, total, reminder)


def prepare_edit(session: Session, cfg: TenantConfig, tenant: Tenant, action: DunningAction,
                 subject: str, body_text: str) -> Draft:  # fmt: skip
    """Variabili sostituite e controllo dei dati, senza salvare: per l'anteprima e per
    `edit_message`, così quello che si vede è quello che si salva."""
    if action.message_id is None:
        raise EditError(f"azione {action.id}: messaggio non ancora generato")
    msg = session.get(Message, action.message_id)
    composer = Composer(session, cfg, tenant)
    lang = load_language(cfg.slug, msg.generation["lingua"])
    values = variable_values(composer, action, lang)
    subject = fill_variables(subject, values).strip()
    body_text = fill_variables(body_text, values).strip() + "\n"
    if not subject or not body_text.strip():
        return Draft(subject, body_text, "", ["oggetto e testo non possono essere vuoti"], values)
    if (subject, body_text) == (msg.subject, msg.body_text):
        return Draft(subject, body_text, msg.body_html or text_html(body_text), [], values)
    if not composer.rows(action):
        return Draft(subject, body_text, text_html(body_text), ["nessuna fattura da citare"],
                     values)  # fmt: skip
    composed = composer.build(action)
    problems = verify_message(body_text, composed.expected, lang)
    body_html = text_html(body_text, _tables(composer, action, lang))
    return Draft(subject, body_text, body_html, problems, values)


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
    draft = prepare_edit(session, cfg, tenant, action, subject, body_text)
    if draft.problems:
        raise EditError("controllo dei dati fallito: " + "; ".join(draft.problems))
    if (draft.subject, draft.body_text) == (msg.subject, msg.body_text):
        return msg  # niente da cambiare
    before = {"oggetto": msg.subject, "testo": msg.body_text}
    msg.subject, msg.body_text, msg.body_html = draft.subject, draft.body_text, draft.body_html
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
