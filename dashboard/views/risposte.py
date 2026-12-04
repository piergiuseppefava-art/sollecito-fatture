"""Risposte da gestire: la coda manuale delle risposte dei clienti (Fase 9)."""

from datetime import date
from decimal import Decimal
from html import escape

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
from dashboard import ui
from dashboard.common import (
    CATEGORY_LABELS,
    act,
    all_done,
    back_to_today,
    ctx,
    pager,
    pager_nav,
    untrusted,
)

CATEGORY_TONES = {"contestazione": "warn", "dilazione": "warn", "promessa": "info",
                  "gia_pagato": "ok", "contatto_errato": "violet"}  # fmt: skip
ORDER = {"contestazione": 0, "dilazione": 1, "promessa": 2, "contatto_errato": 3}


def italian_date(value) -> str:
    """«2026-09-11» → «11/09/2026»; il resto com'è."""
    try:
        return f"{date.fromisoformat(str(value)):%d/%m/%Y}"
    except ValueError:
        return str(value)


def facts_html(data: dict) -> str:
    """Cosa ha capito il sistema e cosa ha già fatto. Viene dal modello (che legge testo non
    fidato) e dal codice: tutto passa da `escape`, niente markdown né link."""
    rows = []
    for key, label in (("data_promessa", "Data promessa"), ("importo_promesso", "Importo"),
                       ("nuovo_contatto", "Nuovo contatto")):  # fmt: skip
        if data.get(key):
            rows.append(("", f"{label}: {italian_date(data[key])}"))
    if data.get("fatture"):
        rows.append(("", "Fatture citate: " + ", ".join(map(str, data["fatture"]))))
    rows += [("ok", f"Già fatto dal sistema: {a}") for a in data.get("azioni") or []]
    rows += [("warn", f"Da fare: {t}") for t in data.get("da_fare") or []]
    rows += [("muted", f"Nota del sistema: {m}") for m in data.get("motivi") or []]
    summary = (f'<div class="sl-summary">{escape(str(data["riassunto"]))}</div>'
               if data.get("riassunto") else "")  # fmt: skip
    items = "".join(f'<li class="{t}">{escape(str(text))}</li>' for t, text in rows)
    return summary + (f'<ul class="sl-facts">{items}</ul>' if items else "")


def show_reply(c, msg: Message, more: bool = False) -> None:
    data = msg.classification_data or {}
    customer = c.session.get(Customer, msg.customer_id) if msg.customer_id else None
    kind = msg.classification or ""
    pills = [(CATEGORY_LABELS.get(kind, "non classificata").capitalize(),
              CATEGORY_TONES.get(kind, ""))]  # fmt: skip
    pills += [(CATEGORY_LABELS.get(k, k), "") for k in data.get("altre_categorie") or []]
    if customer is None:
        pills.append(("da collegare a un cliente", "warn"))
    conf = msg.classification_confidence
    when = msg.received_at.astimezone() if msg.received_at else None
    # Con una data di lavoro nel passato (demo, prove) l'orologio vero darebbe date future.
    received = f"{when:%d/%m/%Y %H:%M}" if when and when.date() <= c.day else ""
    with st.container(key=f"card-reply{msg.id}"):
        meta = f"da {msg.from_address or '-'}"
        if conf is not None:  # sicurezza del classificatore, da 0 a 1
            meta += f" · sicura al {ui.num(Decimal(str(conf)) * 100)}%"
        st.html(ui.item_head_html(f"Ricevuta il {received}" if received else "Risposta",
                                  customer.legal_name if customer else "Cliente non riconosciuto",
                                  pills, "", meta))  # fmt: skip
        facts = facts_html(data)
        if facts:
            st.html(ui.section_html("Cosa ha capito il sistema.") + facts)
        st.html(ui.section_html("Testo del cliente.", "Riportato com'è: è un dato non fidato."))
        untrusted(f"{msg.subject or ''}\n\n{msg.body_text or ''}")

        if msg.customer_id is None:
            customers = dict(c.session.execute(
                select(Customer.id, Customer.legal_name)
                .where(Customer.tenant_id == c.tenant.id).order_by(Customer.legal_name)
            ).all())  # fmt: skip
            with st.form(f"link{msg.id}"):
                cid = st.selectbox("Di quale cliente è?", list(customers),
                                   format_func=lambda k: customers[k])  # fmt: skip
                if st.form_submit_button("Collega e classifica di nuovo", disabled=not c.can_act):
                    act(c, lambda: link_reply(c.session, c.tenant, msg.id,
                                              c.session.get(Customer, cid), c.user),
                        "Risposta collegata: sarà classificata al prossimo «Ricevi» "
                        "(pagina Oggi)")  # fmt: skip
        if data.get("nuovo_contatto") and msg.classification == "contatto_errato":
            st.html(f'<div class="sl-why"><b>Nuovo referente proposto:</b> '
                    f"{escape(str(data['nuovo_contatto']))}</div>")  # fmt: skip
            a, b = st.columns(2)
            keep = a.checkbox("Lascia attivo chi ha risposto", key=f"keep{msg.id}")
            if a.button("Conferma il nuovo contatto", key=f"cc{msg.id}", disabled=not c.can_act):
                act(c, lambda: confirm_contact(c.session, c.tenant, msg.id, c.user, not keep),
                    f"Nuovo referente: {data['nuovo_contatto']}")  # fmt: skip
            if b.button("Rifiuta la proposta", key=f"cr{msg.id}", disabled=not c.can_act):
                act(c, lambda: reject_contact(c.session, c.tenant, msg.id, c.user),
                    "Proposta rifiutata")  # fmt: skip

        note = st.text_input("Cosa hai fatto (facoltativo, resta nella storia del cliente)",
                             key=f"note{msg.id}")  # fmt: skip
        done, redo, ref = st.columns([1.9, 1.5, 1.9])
        label = "✅ Gestita, passa alla prossima" if more else "✅ Gestita"
        if done.button(label, key=f"done{msg.id}", type="primary", disabled=not c.can_act,
                       width="stretch"):  # fmt: skip
            act(c, lambda: close_reply(c.session, c.tenant, msg.id, c.user, note),
                "Risposta gestita: tolta dalla coda")  # fmt: skip
        if redo.button("Classifica di nuovo", key=f"redo{msg.id}", disabled=not c.can_act,
                       width="stretch"):  # fmt: skip
            act(c, lambda: reset_reply(c.session, c.tenant, msg.id, c.user),
                "Sarà classificata al prossimo «Ricevi» (pagina Oggi)")  # fmt: skip
        if msg.customer_id and msg.contact_id is None and msg.from_address:
            with ref.popover("Aggiungi come referente", width="stretch"):
                st.caption(f"{msg.from_address} diventa un referente del cliente.")
                role = st.radio("Ruolo", ["other", "administration"], key=f"role{msg.id}",
                                format_func=lambda r: "solo riconosciuto" if r == "other"
                                else "amministrazione (riceve anche i solleciti)")  # fmt: skip
                if st.button("Aggiungi", key=f"ref{msg.id}", disabled=not c.can_act):
                    act(c, lambda: add_sender_as_contact(c.session, c.tenant, msg.id, c.user,
                                                         role),
                        "Referente aggiunto: «Classifica di nuovo» per farla agire")  # fmt: skip


def render() -> None:
    c = ctx()
    queue = review_queue(c.session, c.tenant)
    with st.container(key="column"):
        back_to_today()
        if not queue:
            ui.header(f"Risposte · {ui.long_date(c.day)}", "Nessuna risposta da leggere.",
                      "Le risposte nuove arrivano con «Ricevi» nella pagina Oggi.")  # fmt: skip
            all_done()
            return
        n = len(queue)
        ui.header(f"Risposte · {ui.long_date(c.day)}",
                  f"{n} {'risposta' if n == 1 else 'risposte'} da leggere.",
                  "Il sistema ha già fatto quello che poteva: qui decidi tu.")  # fmt: skip
        ui.need_name(c)
        queue.sort(key=lambda m: (ORDER.get(m.classification or "", 9), m.id))
        pos = pager("risposte", n, "Da leggere")
        for msg in queue if pos is None else [queue[pos]]:
            show_reply(c, msg, more=n > 1)
        pager_nav("risposte", n, pos)
