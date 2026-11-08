"""Simulatore (solo database della demo): una risposta "del cliente" a un sollecito inviato.

La risposta passa da Mailpit come una vera: poi «Ricevi e classifica» nella pagina Giornata.
"""

import streamlit as st
from sqlalchemy import select

from app.messaging.cli import simulated_reply
from app.messaging.send import SendError, sender_from_env
from app.models import Customer, Message
from app.models.enums import MessageDirection, MessageStatus
from dashboard.common import ctx

EXAMPLES = {
    "Già pagato": "Buongiorno, il bonifico è partito ieri dalla nostra banca.\nSaluti",
    "Promessa": "Buongiorno, pagheremo entro fine mese.\nGrazie per la pazienza",
    "Contestazione": "Buongiorno, non paghiamo: metà del materiale è arrivato danneggiato.",
    "Copia fattura": "Buongiorno, potete mandarci copia delle fatture scadute?\nGrazie",
    "Dilazione": "Buongiorno, possiamo pagare lo scaduto in tre rate mensili?",
    "Fuori ufficio": "Sono fuori ufficio fino a lunedì con accesso limitato alla posta.",
    "Contatto sbagliato": "Non mi occupo più dei pagamenti: scrivete a "
                          "contabilita@nuovo-indirizzo.example",
}  # fmt: skip


def render() -> None:
    c = ctx()
    st.title("Simulatore di risposte (demo)")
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
        st.info("Nessun messaggio inviato: prima «Ricontrolla e invia» nella pagina Giornata.")
        return
    options = {m.id: f"{name} — {m.subject}" for m, name in sent}
    msg_id = st.selectbox("Rispondi al messaggio", list(options), format_func=lambda k: options[k])
    example = st.selectbox("Esempio", list(EXAMPLES))
    with st.form("reply"):
        text = st.text_area("Testo della risposta", value=EXAMPLES[example], height=150)
        other = st.text_input("Mittente diverso (vuoto = il destinatario del sollecito)")
        if st.form_submit_button("Invia la risposta a Mailpit"):
            msg = c.session.get(Message, msg_id)
            try:
                sender_from_env().send(simulated_reply(c.cfg, msg, text, other or None,
                                                       no_refs=bool(other)))  # fmt: skip
            except SendError as exc:
                st.error(f"Mailpit non raggiungibile: {exc}")
            else:
                st.success("Risposta in Mailpit: ora «Ricevi e classifica» nella pagina Giornata.")
