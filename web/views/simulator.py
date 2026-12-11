"""Simulatore (solo database della demo): una risposta «del cliente» a un sollecito inviato.

La risposta passa da Mailpit come una vera; poi «Ricevi le risposte» la legge e la classifica.
Le frasi d'esempio e le funzioni qui sotto servono anche alla vecchia pagina Streamlit.
"""

from datetime import date, timedelta

from sqlalchemy import select

from app.models import Customer, DunningAction, DunningActionItem, Installment, Invoice, Message
from app.models.enums import MessageDirection, MessageStatus
from web.context import Ctx

# {fattura} = le fatture del messaggio scelto; {data} = un venerdì fra una o due settimane.
EXAMPLES = {
    "Già pagato": "Buongiorno, il bonifico è partito ieri dalla nostra banca.\nSaluti",
    "Promessa": "Buongiorno, abbiamo messo in pagamento {fattura}: il bonifico partirà "
                "{data}.\nGrazie per la pazienza",
    "Contestazione": "Buongiorno, per {fattura} non paghiamo: metà del materiale è arrivato "
                     "danneggiato. Vi abbiamo già mandato le foto.",
    "Copia fattura": "Buongiorno, potete mandarci copia delle fatture scadute?\nGrazie",
    "Dilazione": "Buongiorno, possiamo pagare lo scaduto in tre rate mensili?",
    "Fuori ufficio": "Sono fuori ufficio fino a lunedì con accesso limitato alla posta.",
    "Contatto sbagliato": "Non mi occupo più dei pagamenti: scrivete a "
                          "contabilita@nuovo-indirizzo.example",
}  # fmt: skip

MONTHS = (
    "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre"
).split()
DAYS = "lunedì martedì mercoledì giovedì venerdì sabato domenica".split()


def promise_day(today: date) -> date:
    """Il primo venerdì dopo almeno una settimana: una data credibile per una promessa."""
    d = today + timedelta(days=7)
    return d + timedelta(days=(4 - d.weekday()) % 7)


def long_date(d: date) -> str:
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"


def invoice_numbers(session, tenant_id: int, message_id: int) -> list[str]:
    rows = session.execute(
        select(Invoice.number)
        .join(Installment, Installment.invoice_id == Invoice.id)
        .join(DunningActionItem, DunningActionItem.installment_id == Installment.id)
        .join(DunningAction, DunningAction.id == DunningActionItem.action_id)
        .where(DunningAction.tenant_id == tenant_id, DunningAction.message_id == message_id)
        .distinct()
        .order_by(Invoice.number)
    ).scalars()  # fmt: skip
    return list(rows)


def example_text(template: str, numbers: list[str], today: date) -> str:
    if len(numbers) == 1:
        invoices = f"la fattura {numbers[0]}"
    elif numbers:
        invoices = "le fatture " + ", ".join(numbers[:-1]) + f" e {numbers[-1]}"
    else:
        invoices = "la fattura"
    return template.format(fattura=invoices, data=long_date(promise_day(today)))


def sent_messages(c: Ctx, limit: int = 200) -> list[tuple[Message, str]]:
    return [(m, name) for m, name in c.db.execute(
        select(Message, Customer.legal_name)
        .join(Customer, Customer.id == Message.customer_id)
        .where(Message.tenant_id == c.tenant.id, Message.direction == MessageDirection.OUTBOUND,
               Message.status == MessageStatus.SENT)
        .order_by(Message.id.desc()).limit(limit))]  # fmt: skip


def panel_context(c: Ctx, params) -> dict:
    sent = sent_messages(c)
    ids = {m.id for m, _ in sent}
    raw = params.get("messaggio") or ""
    chosen = int(raw) if raw.isdigit() and int(raw) in ids else (sent[0][0].id if sent else None)
    example = params.get("esempio") if params.get("esempio") in EXAMPLES else "Promessa"
    numbers = invoice_numbers(c.db, c.tenant.id, chosen) if chosen else []
    return {"sent": sent, "chosen": chosen, "examples": list(EXAMPLES), "example": example,
            "text": example_text(EXAMPLES[example], numbers, c.day)}  # fmt: skip
