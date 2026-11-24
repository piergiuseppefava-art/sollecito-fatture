"""Risposte da gestire: la coda manuale delle risposte dei clienti (Fase 9)."""

import streamlit as st
from sqlalchemy import select

from app.models import Customer, Message
from app.replies.manual import (
    add_sender_as_contact,
    close_reply,
    confirm_contact,
    link_reply,
    reject_contact,
    reset_reply,
    review_queue,
)
from dashboard.common import CATEGORY_LABELS, act, ctx, untrusted


def show_reply(c, msg: Message) -> None:
    data = msg.classification_data or {}
    customer = c.session.get(Customer, msg.customer_id) if msg.customer_id else None
    category = CATEGORY_LABELS.get(msg.classification or "", "non classificata")
    who = customer.legal_name if customer else "NON collegata"
    received = msg.received_at.strftime("%d/%m/%Y %H:%M") if msg.received_at else ""
    with st.expander(f"{category.upper()} — {who} — {msg.from_address} — {received}"):
        # Riassunto e frammenti vengono dal modello o dal testo del cliente: solo testo semplice.
        if data.get("riassunto"):
            st.text(f"Riassunto: {data['riassunto']}")
        conf = msg.classification_confidence
        st.caption(f"Risposta {msg.id} · confidenza {conf if conf is not None else '-'}"
                   + (f" · altre categorie: {', '.join(data.get('altre_categorie') or [])}"
                      if data.get("altre_categorie") else ""))  # fmt: skip
        for key, label in (("data_promessa", "Data promessa"), ("importo_promesso", "Importo"),
                           ("nuovo_contatto", "Nuovo contatto")):  # fmt: skip
            if data.get(key):
                st.text(f"{label}: {data[key]}")
        if data.get("fatture"):
            st.text("Fatture citate: " + ", ".join(data["fatture"]))
        for a in data.get("azioni") or []:
            st.text(f"✔ fatto in automatico: {a}")
        for t in data.get("da_fare") or []:
            st.text(f"➜ da fare: {t}")
        for m in data.get("motivi") or []:
            st.text(f"  nota del sistema: {m}")
        st.markdown("**Oggetto e testo del cliente** (dato non fidato, riportato com'è):")
        untrusted(f"{msg.subject or ''}\n\n{msg.body_text or ''}")

        if msg.customer_id is None:
            customers = dict(c.session.execute(
                select(Customer.id, Customer.legal_name)
                .where(Customer.tenant_id == c.tenant.id).order_by(Customer.legal_name)
            ).all())  # fmt: skip
            with st.form(f"link{msg.id}"):
                cid = st.selectbox("Collega al cliente", list(customers),
                                   format_func=lambda k: customers[k])  # fmt: skip
                if st.form_submit_button("Collega e classifica di nuovo", disabled=not c.can_act):
                    act(c, lambda: link_reply(c.session, c.tenant, msg.id,
                                              c.session.get(Customer, cid), c.user),
                        "Risposta collegata: sarà classificata al prossimo «Ricevi e "
                        "classifica» (pagina Giornata)")  # fmt: skip
        if data.get("nuovo_contatto") and msg.classification == "contatto_errato":
            a, b = st.columns(2)
            keep = a.checkbox("Lascia attivo chi ha risposto", key=f"keep{msg.id}")
            if a.button("Conferma il nuovo contatto", key=f"cc{msg.id}", disabled=not c.can_act):
                act(c, lambda: confirm_contact(c.session, c.tenant, msg.id, c.user, not keep),
                    f"Nuovo referente: {data['nuovo_contatto']}")  # fmt: skip
            if b.button("Rifiuta la proposta", key=f"cr{msg.id}", disabled=not c.can_act):
                act(c, lambda: reject_contact(c.session, c.tenant, msg.id, c.user),
                    "Proposta rifiutata")  # fmt: skip
        if msg.customer_id and msg.contact_id is None and msg.from_address:
            role = st.radio("Ruolo", ["other", "administration"], horizontal=True,
                            key=f"role{msg.id}",
                            format_func=lambda r: "solo riconosciuto" if r == "other"
                            else "amministrazione (riceve anche i solleciti)")  # fmt: skip
            if st.button(f"Aggiungi {msg.from_address} come referente", key=f"ref{msg.id}",
                         disabled=not c.can_act):  # fmt: skip
                act(c, lambda: add_sender_as_contact(c.session, c.tenant, msg.id, c.user, role),
                    "Referente aggiunto: «Classifica di nuovo» per farla agire")  # fmt: skip
        with st.form(f"close{msg.id}"):
            note = st.text_input("Cosa è stato fatto (facoltativo)")
            a, b = st.columns(2)
            if a.form_submit_button("✅ Gestita: togli dalla coda", disabled=not c.can_act):
                act(c, lambda: close_reply(c.session, c.tenant, msg.id, c.user, note),
                    f"Risposta {msg.id} gestita")  # fmt: skip
            if b.form_submit_button("Classifica di nuovo", disabled=not c.can_act):
                act(c, lambda: reset_reply(c.session, c.tenant, msg.id, c.user),
                    "Sarà classificata al prossimo «Ricevi e classifica»")  # fmt: skip
        if customer:
            st.caption("Blocchi, promesse e referenti del cliente: pagina Clienti.")


def render() -> None:
    c = ctx()
    st.title("Risposte da gestire")
    queue = review_queue(c.session, c.tenant)
    if not queue:
        st.success("Nessuna risposta in coda.")
        return
    order = {"contestazione": 0, "dilazione": 1, "promessa": 2, "contatto_errato": 3}
    queue.sort(key=lambda m: (order.get(m.classification or "", 9), m.id))
    st.caption(f"{len(queue)} risposte aspettano una persona (prima contestazioni e dilazioni).")
    for msg in queue:
        show_reply(c, msg)
