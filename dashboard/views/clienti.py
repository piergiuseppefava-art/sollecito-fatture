"""Scheda cliente: saldo, rate, pagamenti, messaggi, blocchi, promesse, note, referenti."""

from decimal import Decimal
from html import escape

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
    PromiseStatus,
)
from app.receivables.aging import customer_balances, installment_lines
from dashboard import ui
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
    cid = st.selectbox("Cliente (scrivi per cercare)", list(options), index=index,
                       format_func=lambda k: options[k])  # fmt: skip
    st.session_state["cliente"] = cid
    return c.session.get(Customer, cid) if cid else None


STATUS = {"confirmed": "confermato", "proposed": "da confermare"}
PROMISE_STATUS = {"open": "in attesa (sollecito sospeso)", "kept": "mantenuta",
                  "broken": "non mantenuta", "cancelled": "annullata"}  # fmt: skip
PROMISE_SOURCE = {"email": "per email", "phone": "al telefono", "manual": "a mano"}
METHOD = {"exact": "automatico (fattura e importo)", "customer_amount": "automatico (importo)",
          "fuzzy": "automatico (nome simile)", "llm": "proposto con l'AI", "manual": "a mano",
          "credit_note": "nota di credito"}  # fmt: skip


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
             "Rata": seq, "Stato": STATUS.get(a.status, a.status),
             "Metodo": METHOD.get(a.method, a.method), "Importo": eur(a.amount)}
            for a, d, n, seq in rows]  # fmt: skip


def render() -> None:
    with st.container(key="column"):
        page()


def page() -> None:
    c = ctx()
    ui.header(f"Clienti · {ui.long_date(c.day)}", "Scheda cliente.",
              "Tutto quello che sappiamo di un cliente, in un posto.")  # fmt: skip
    ui.need_name(c)
    customer = pick_customer(c)
    if customer is None:
        return
    balance = next((b for b in customer_balances(c.session, c.cfg, c.tenant.id, c.day)
                    if b.customer_id == customer.id), None)  # fmt: skip
    case = c.session.scalar(select(DunningCase).where(
        DunningCase.tenant_id == c.tenant.id, DunningCase.customer_id == customer.id,
        DunningCase.status == "open"))  # fmt: skip
    active_holds = [h for h in c.session.scalars(select(Hold).where(
        Hold.tenant_id == c.tenant.id, Hold.customer_id == customer.id,
        Hold.released_at.is_(None))) if h.expires_on is None or h.expires_on >= c.day]  # fmt: skip
    excluded = c.cfg.dunning.excluded_customers
    pills = []
    if case:
        level = (case.current_level or "aperta").replace("_", " ")
        pills.append((f"pratica: {level}", "warn"))
    pills += [(f"bloccato: {HOLD_LABELS.get(h.reason, h.reason)}", "violet") for h in active_holds]
    promised = c.session.scalars(select(Promise).where(
        Promise.tenant_id == c.tenant.id, Promise.customer_id == customer.id,
        Promise.status == PromiseStatus.OPEN).order_by(Promise.promised_date)).first()  # fmt: skip
    if promised:
        pills.append((f"promette di pagare il {promised.promised_date:%d/%m}", "info"))
    if customer.erp_code in excluded:
        pills.append(("escluso dai solleciti", ""))
    if not pills:
        pills.append(("nessuna pratica aperta", "ok"))
    overdue = balance.overdue if balance else Decimal(0)
    with st.container(key="card-customer"):
        st.html(ui.item_head_html(customer.erp_code or "Cliente", customer.legal_name, pills,
                                  eur(overdue), "scaduto"))  # fmt: skip
        if customer.erp_code in excluded:
            why = excluded[customer.erp_code]
            st.html('<div class="sl-why"><b>Escluso dal sollecito automatico</b> '
                    f"(configurazione dell'azienda){escape(': ' + why) if why else ''}. "
                    "Il sistema non propone azioni.</div>")  # fmt: skip
        lines = installment_lines(c.session, c.cfg, c.tenant.id, c.day, customer_id=customer.id,
                                  open_only=True)  # fmt: skip
        late = [x for x in lines if x.days_overdue]
        st.html(ui.kpis_html([
            ui.Kpi("A scadere", *ui.money(balance.not_due if balance else 0)),
            ui.Kpi("Rate scadute", str(len(late)), note=f"su {len(lines)} aperte"),
            ui.Kpi("Ritardo massimo", str(balance.max_days_overdue if balance else 0), "giorni"),
        ]))  # fmt: skip
        details = [f"P.IVA {customer.vat_number}" if customer.vat_number else "",
                   f"pagamento {customer.erp_payment_code}" if customer.erp_payment_code else "",
                   customer.city or "", f"PEC {customer.pec}" if customer.pec else ""]  # fmt: skip
        st.caption(" · ".join(d for d in details if d))

    t = st.tabs(["Rate aperte", "Pagamenti", "Messaggi", "Blocchi e promesse", "Note",
                 "Referenti"])  # fmt: skip
    with t[0]:
        if not lines:
            st.caption("Nessuna rata aperta.")
        else:
            pending = any(x.pending for x in lines)  # colonna solo se serve
            heads = ["Fattura", "Rata", "Emessa", "Scadenza", "Residuo", "Ritardo"]
            rows = [[x.number, str(x.seq), f"{x.issue_date:%d/%m/%Y}",
                     f"{x.due_date:%d/%m/%Y}" if x.due_date else "-", eur(x.residual),
                     f"{x.days_overdue} gg" if x.days_overdue else "-"]
                    + ([eur(x.pending) if x.pending else ""] if pending else [])
                    for x in lines]  # fmt: skip
            st.html(ui.table_html(heads + (["Da confermare"] if pending else []), rows,
                                  right=3 if pending else 2))  # fmt: skip
    with t[1]:
        rows = payments(c, customer)
        if not rows:
            st.caption("Nessun pagamento registrato.")
        else:
            st.html(ui.table_html(list(rows[0]), [[str(v) for v in r.values()] for r in rows],
                                  right=1))  # fmt: skip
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
                    st.html(
                        ui.mail_html(
                            ", ".join(m.to_addresses),
                            m.subject or "",
                            m.body_text or "",
                            ", ".join(m.cc_addresses or []),
                        )
                    )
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
            st.write(f"🤝 Promessa di pagamento al {p.promised_date:%d/%m/%Y}"
                     + (f" di {eur(p.amount)}" if p.amount else "")
                     + f" — {PROMISE_STATUS.get(p.status, p.status)} — "
                     f"{PROMISE_SOURCE.get(p.source, p.source)}, da {p.created_by}")  # fmt: skip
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
