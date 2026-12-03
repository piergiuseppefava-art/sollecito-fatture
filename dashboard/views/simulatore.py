"""Simulatore (solo database della demo): una risposta "del cliente" a un sollecito inviato.

La risposta passa da Mailpit come una vera: poi «Ricevi e classifica» nella pagina Giornata.
"""

from datetime import date, timedelta

import streamlit as st
from sqlalchemy import select

from app.messaging.cli import simulated_reply
from app.models import Customer, DunningAction, DunningActionItem, Installment, Invoice, Message
from app.models.enums import MessageDirection, MessageStatus
from app.sending.transport import SendError, mailpit_sender
from dashboard import ui
from dashboard.common import ctx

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


def render() -> None:
    c = ctx()
    ui.header("Simulatore · solo demo", "Fai rispondere un cliente.",
              "La risposta arriva nella casella di prova come una vera; poi la legge il passo 5 "
              "della Giornata.")  # fmt: skip
    if not c.demo:
        st.error("Solo sul database della demo (SOLLECITO_DB=demo).")
        return
    sent = c.session.execute(
        select(Message, Customer.legal_name)
        .join(Customer, Customer.id == Message.customer_id)
        .where(Message.tenant_id == c.tenant.id, Message.direction == MessageDirection.OUTBOUND,
               Message.status == MessageStatus.SENT)
        .order_by(Message.id.desc())
    ).all()  # fmt: skip
    if not sent:
        st.html('<div class="sl-hint">Nessuna email inviata a cui rispondere: prima il passo 4 '
                "della Giornata («Ricontrolla e invia»).</div>")  # fmt: skip
        return
    options = {m.id: f"{name} — {m.subject}" for m, name in sent}
    with st.container(key="card-sim"):
        ui.section("1. A quale email risponde.", f"{len(sent)} inviate.")
        msg_id = st.selectbox("Rispondi al messaggio", list(options),
                              format_func=lambda k: options[k])  # fmt: skip
        ui.section("2. Cosa risponde.", "Un esempio pronto, che puoi cambiare.")
        example = st.selectbox("Esempio", list(EXAMPLES))
        numbers = invoice_numbers(c.session, c.tenant.id, msg_id)
        with st.form(f"reply-{msg_id}-{example}", border=False):
            text = st.text_area("Testo della risposta", height=150,
                                value=example_text(EXAMPLES[example], numbers, c.day))  # fmt: skip
            other = st.text_input("Mittente diverso (vuoto = il destinatario del sollecito)")
            if st.form_submit_button("Invia la risposta a Mailpit", type="primary"):
                msg = c.session.get(Message, msg_id)
                try:
                    mailpit_sender().send(simulated_reply(c.cfg, msg, text, other or None,
                                                          no_refs=bool(other)))  # fmt: skip
                except SendError as exc:
                    st.error(f"Mailpit non raggiungibile: {exc}")
                else:
                    st.success("Risposta nella casella di prova: ora il passo 5 della Giornata, "
                               "«Ricevi e classifica».")  # fmt: skip
    giornata = st.session_state.get("_pages", {}).get("giornata")
    if giornata is not None:
        with st.container(key="cta-sim"):
            st.page_link(giornata, label="Vai alla Giornata →")
