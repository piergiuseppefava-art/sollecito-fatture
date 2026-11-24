"""Scheda cliente: saldo, rate, pagamenti, messaggi, blocchi, promesse, note, referenti."""

from decimal import Decimal

import streamlit as st
from sqlalchemy import select

from app.customer_admin import add_contact, add_note, notes, set_active, set_primary
from app.dunning.manual import block, promise, release
from app.models import (
    Allocation,
    BankTransaction,
    Contact,
    Customer,
    DunningCase,
    Hold,
    Installment,
    Invoice,
    Message,
    Promise,
)
from app.models.enums import (
    AllocationStatus,
    ContactRole,
    HoldReason,
    MessageDirection,
    PromiseSource,
)
from app.receivables.aging import customer_balances, installment_lines
from dashboard.common import CATEGORY_LABELS, HOLD_LABELS, act, ctx, eur, untrusted


def pick_customer(c) -> Customer | None:
    rows = c.session.execute(
        select(Customer.id, Customer.legal_name, Customer.erp_code)
        .where(Customer.tenant_id == c.tenant.id)
        .order_by(Customer.legal_name)
    ).all()
    options = {cid: f"{name} ({code})" if code else name for cid, name, code in rows}
    wanted = st.session_state.get("cliente")
    index = list(options).index(wanted) if wanted in options else 0
    cid = st.selectbox("Cliente", list(options), index=index, format_func=lambda k: options[k])
    st.session_state["cliente"] = cid
    return c.session.get(Customer, cid) if cid else None


def payments(c, customer: Customer) -> list[dict]:
    rows = c.session.execute(
        select(Allocation, BankTransaction.booking_date, Invoice.number, Installment.seq)
        .join(Installment, Installment.id == Allocation.installment_id)
        .join(Invoice, Invoice.id == Installment.invoice_id)
        .outerjoin(BankTransaction, BankTransaction.id == Allocation.bank_transaction_id)
        .where(Allocation.tenant_id == c.tenant.id, Invoice.customer_id == customer.id,
               Allocation.status != AllocationStatus.CANCELLED)
        .order_by(BankTransaction.booking_date.desc().nulls_last(), Allocation.id.desc())
    ).all()  # fmt: skip
    return [{"Data": d.strftime("%d/%m/%Y") if d else "nota di credito", "Fattura": n,
             "Rata": seq, "Importo": eur(a.amount), "Stato": a.status, "Metodo": a.method}
            for a, d, n, seq in rows]  # fmt: skip


def render() -> None:
    c = ctx()
    st.title("Clienti")
    customer = pick_customer(c)
    if customer is None:
        return
    excluded = c.cfg.dunning.excluded_customers
    if customer.erp_code in excluded:
        why = excluded[customer.erp_code]
        st.warning("Escluso dal sollecito automatico (configurazione dell'azienda)"
                   + (f": {why}" if why else "") + ". Il motore non propone azioni.")  # fmt: skip
    balance = next((b for b in customer_balances(c.session, c.cfg, c.tenant.id, c.day)
                    if b.customer_id == customer.id), None)  # fmt: skip
    k = st.columns(4)
    k[0].metric("Scaduto", eur(balance.overdue if balance else 0))
    k[1].metric("A scadere", eur(balance.not_due if balance else 0))
    k[2].metric("Ritardo massimo", f"{balance.max_days_overdue if balance else 0} gg")
    case = c.session.scalar(select(DunningCase).where(
        DunningCase.tenant_id == c.tenant.id, DunningCase.customer_id == customer.id,
        DunningCase.status == "open"))  # fmt: skip
    k[3].metric("Pratica", f"{case.id} — {case.current_level or 'aperta'}" if case else "nessuna")
    st.caption(f"{customer.legal_name} · P.IVA {customer.vat_number or '-'} · "
               f"PEC {customer.pec or '-'} · pagamento {customer.erp_payment_code or '-'} · "
               f"{customer.city or ''}")  # fmt: skip

    t = st.tabs(["Rate aperte", "Pagamenti", "Messaggi", "Blocchi e promesse", "Note",
                 "Referenti"])  # fmt: skip
    with t[0]:
        lines = installment_lines(c.session, c.cfg, c.tenant.id, c.day, customer_id=customer.id,
                                  open_only=True)  # fmt: skip
        st.dataframe([{"Fattura": x.number, "Rata": x.seq, "Emessa": x.issue_date.strftime(
            "%d/%m/%Y"), "Scadenza": x.due_date.strftime("%d/%m/%Y") if x.due_date else "-",
            "Importo": eur(x.amount), "Residuo": eur(x.residual),
            "Ritardo (gg)": x.days_overdue or 0, "In attesa di conferma": eur(x.pending)
            if x.pending else ""} for x in lines], hide_index=True,
            width="stretch")  # fmt: skip
    with t[1]:
        st.dataframe(payments(c, customer), hide_index=True, width="stretch")
    with t[2]:
        msgs = c.session.scalars(select(Message).where(
            Message.tenant_id == c.tenant.id, Message.customer_id == customer.id
        ).order_by(Message.id.desc())).all()  # fmt: skip
        if not msgs:
            st.caption("Nessun messaggio.")
        for m in msgs:
            when = m.sent_at or m.received_at or m.created_at
            if m.direction == MessageDirection.INBOUND:
                label = (f"⬅ ricevuto {when:%d/%m/%Y} da {m.from_address} — "
                         f"{CATEGORY_LABELS.get(m.classification or '', 'non classificata')} "
                         f"({m.status})")  # fmt: skip
            else:
                label = f"➡ {m.status} {when:%d/%m/%Y} — {m.subject}"
            with st.expander(label):
                if m.direction == MessageDirection.INBOUND:
                    untrusted(f"{m.subject or ''}\n\n{m.body_text or ''}")
                else:
                    st.caption(f"A: {', '.join(m.to_addresses)}")
                    st.code(m.body_text or "", language=None, wrap_lines=True)
    with t[3]:
        holds = c.session.scalars(select(Hold).where(
            Hold.tenant_id == c.tenant.id, Hold.customer_id == customer.id
        ).order_by(Hold.id.desc())).all()  # fmt: skip
        invoices = dict(c.session.execute(select(Invoice.id, Invoice.number).where(
            Invoice.customer_id == customer.id)).all())  # fmt: skip
        for h in holds:
            active = h.released_at is None and (h.expires_on is None or h.expires_on >= c.day)
            what = f"fattura {invoices.get(h.invoice_id)}" if h.invoice_id else "tutto il cliente"
            text = (f"{'🔒 ATTIVO' if active else 'chiuso'} — {HOLD_LABELS.get(h.reason, h.reason)}"
                    f" su {what} — dal {h.starts_on:%d/%m/%Y}"
                    + (f" ({(c.day - h.starts_on).days} giorni)" if active else "")
                    + (f" fino al {h.expires_on:%d/%m/%Y}" if h.expires_on else " fino a revoca")
                    + f" — {h.created_by}")  # fmt: skip
            cols = st.columns([5, 1])
            cols[0].write(text)
            cols[0].caption(h.note or "")
            if active and cols[1].button("Revoca", key=f"rel{h.id}", disabled=not c.can_act):
                act(c, lambda h=h: release(c.session, c.tenant, h.id, c.user, on=c.day),
                    "Blocco revocato")  # fmt: skip
        proms = c.session.scalars(select(Promise).where(
            Promise.tenant_id == c.tenant.id, Promise.customer_id == customer.id
        ).order_by(Promise.id.desc())).all()  # fmt: skip
        for p in proms:
            st.write(f"🤝 promessa al {p.promised_date:%d/%m/%Y}"
                     + (f" di {eur(p.amount)}" if p.amount else "")
                     + f" — {p.status} — {p.source}, {p.created_by}")  # fmt: skip
        a, b = st.columns(2)
        with a.form("newhold"):
            st.markdown("**Nuovo blocco**")
            reason = st.selectbox("Motivo", [r.value for r in HoldReason],
                                  format_func=lambda r: HOLD_LABELS[r])  # fmt: skip
            inv = st.selectbox("Su", [None, *invoices], format_func=lambda i: "tutto il cliente"
                               if i is None else f"fattura {invoices[i]}")  # fmt: skip
            note = st.text_input("Nota (obbligatoria)")
            until = st.date_input("Fino al (vuoto = fino a revoca)", value=None,
                                  format="DD/MM/YYYY")  # fmt: skip
            if st.form_submit_button("Blocca", disabled=not c.can_act):
                act(c, lambda: block(c.session, c.tenant, customer, c.user, note, on=c.day,
                                     reason=reason, until=until,
                                     invoice_number=invoices.get(inv)),
                    "Blocco registrato")  # fmt: skip
        with b.form("newpromise"):
            st.markdown("**Nuova promessa**")
            when = st.date_input("Data promessa", value=c.day, format="DD/MM/YYYY")
            amount = st.number_input("Importo (0 = tutto lo scaduto)", min_value=0.0, step=100.0)
            source = st.selectbox("Fonte", [PromiseSource.PHONE, PromiseSource.EMAIL,
                                            PromiseSource.MANUAL])  # fmt: skip
            if st.form_submit_button("Registra", disabled=not c.can_act):
                act(c, lambda: promise(c.session, c.tenant, customer, c.user, when, on=c.day,
                                       amount=Decimal(str(amount)) if amount else None,
                                       source=source, cfg=c.cfg),
                    "Promessa registrata")  # fmt: skip
    with t[4]:
        with st.form("note", clear_on_submit=True):
            text = st.text_area("Nuova nota")
            if st.form_submit_button("Aggiungi", disabled=not c.can_act):
                act(c, lambda: add_note(c.session, c.tenant, customer, c.user, text),
                    "Nota aggiunta")  # fmt: skip
        for ev in notes(c.session, c.tenant, customer):
            st.caption(f"{ev.occurred_at:%d/%m/%Y %H:%M} — {ev.actor}")
            st.text(ev.reason or "")
    with t[5]:
        contacts = c.session.scalars(select(Contact).where(
            Contact.tenant_id == c.tenant.id, Contact.customer_id == customer.id
        ).order_by(Contact.role, Contact.id)).all()  # fmt: skip
        for ct in contacts:
            cols = st.columns([4, 1, 1])
            cols[0].write(f"{'⭐ ' if ct.is_primary else ''}{ct.email or ct.phone} — {ct.role}"
                          + ("" if ct.active else " (disattivato)"))  # fmt: skip
            if ct.active and not ct.is_primary and cols[1].button(
                    "Principale", key=f"pr{ct.id}", disabled=not c.can_act):  # fmt: skip
                act(c, lambda ct=ct: set_primary(c.session, c.tenant, ct, c.user),
                    "Referente principale aggiornato")  # fmt: skip
            label = "Disattiva" if ct.active else "Riattiva"
            if cols[2].button(label, key=f"ac{ct.id}", disabled=not c.can_act):
                act(c, lambda ct=ct: set_active(c.session, c.tenant, ct, c.user, not ct.active),
                    "Referente aggiornato")  # fmt: skip
        with st.form("newcontact", clear_on_submit=True):
            email = st.text_input("Nuovo indirizzo email")
            role = st.selectbox("Ruolo", [r.value for r in ContactRole])
            primary = st.checkbox("Principale per questo ruolo")
            if st.form_submit_button("Aggiungi referente", disabled=not c.can_act):
                act(c, lambda: add_contact(c.session, c.tenant, customer, c.user, email, role,
                                           primary=primary),
                    "Referente aggiunto")  # fmt: skip
