"""Simulatore (solo database della demo): una risposta "del cliente" a un sollecito inviato.

La risposta passa da Mailpit come una vera: poi «Ricevi» nella pagina Oggi.
"""

import streamlit as st
from sqlalchemy import select

from app.messaging.cli import simulated_reply
from app.models import Customer, Message
from app.models.enums import MessageDirection, MessageStatus
from app.sending.transport import SendError, mailpit_sender
from dashboard import ui
from dashboard.common import ctx
from web.views.simulator import (  # noqa: F401  (anche per tests e scripts)
    EXAMPLES,
    example_text,
    invoice_numbers,
    long_date,
    promise_day,
)


def render() -> None:
    with st.container(key="column"):
        page()


def page() -> None:
    c = ctx()
    ui.header("Simulatore · solo demo", "Fai rispondere un cliente.",
              "La risposta arriva nella casella di prova come una vera; poi la legge «Ricevi» "
              "nella pagina Oggi.")  # fmt: skip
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
        st.html('<div class="sl-hint">Nessuna email inviata a cui rispondere: prima «Invia le '
                "email» nella pagina Oggi.</div>")  # fmt: skip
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
                    st.success("Risposta nella casella di prova: ora «Ricevi» in Oggi.")
    oggi = st.session_state.get("_pages", {}).get("oggi")
    if oggi is not None:
        with st.container(key="cta-sim"):
            st.page_link(oggi, label="Vai a Oggi →")
