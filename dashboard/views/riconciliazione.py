"""Coda riconciliazione: movimenti in coda manuale o con un abbinamento proposto."""

from decimal import Decimal

import streamlit as st
from sqlalchemy import select

from app.daily import reconciliation_queue
from app.models import Customer, CustomerBankAccount
from app.models.enums import BankAccountStatus
from app.reconciliation import manual
from app.scheduling.aging import installment_lines
from dashboard.common import act, ctx, eur, untrusted


def mctx(c) -> manual.Context:
    return manual.Context.make(c.session, c.tenant, c.user)


def manual_match(c, item) -> None:
    """Abbinamento a mano: cliente, rate aperte, importi (suggeriti: residuo)."""
    customers = dict(
        c.session.execute(
            select(Customer.id, Customer.legal_name)
            .where(Customer.tenant_id == c.tenant.id)
            .order_by(Customer.legal_name)
        ).all()
    )
    default = list(customers).index(item.customer.id) if item.customer else 0
    cid = st.selectbox("Cliente", list(customers), index=default,
                       format_func=lambda k: customers[k], key=f"cust{item.tx.id}")  # fmt: skip
    lines = [x for x in installment_lines(c.session, c.cfg, c.tenant.id, c.day, customer_id=cid,
                                          open_only=True) if x.residual > 0]  # fmt: skip
    if not lines:
        st.caption("Il cliente non ha rate aperte.")
        return
    labels = {
        x.installment_id: f"{x.number} rata {x.seq} — scad. "
        + (f"{x.due_date:%d/%m/%Y}" if x.due_date else "-")
        + f" — residuo {eur(x.residual)}"
        for x in lines
    }
    chosen = st.multiselect("Rate pagate da questo movimento", list(labels),
                            format_func=lambda k: labels[k], key=f"rate{item.tx.id}")  # fmt: skip
    residual = {x.installment_id: x.residual for x in lines}
    amounts = {}
    for rid in chosen:
        amounts[rid] = st.number_input(f"Importo su {labels[rid].split(' — ')[0]}",
                                       min_value=0.01, value=float(residual[rid]), step=0.01,
                                       key=f"amt{item.tx.id}-{rid}")  # fmt: skip
    total = sum((Decimal(str(round(v, 2))) for v in amounts.values()), Decimal(0))
    st.caption(f"Totale abbinato {eur(total)} su un movimento di {eur(item.tx.amount)}")
    if st.button("Abbina", key=f"match{item.tx.id}", disabled=not c.can_act or not chosen):
        targets = [(rid, Decimal(str(round(v, 2)))) for rid, v in amounts.items()]
        act(c, lambda: manual.allocate(manual.Context.make(c.session, c.tenant, c.user),
                                       item.tx.id, targets),
            f"Movimento {item.tx.id} abbinato")  # fmt: skip


def show_item(c, item) -> None:
    tx, res = item.tx, item.result
    label = "PROPOSTA" if res.outcome == "proposed" else "IN CODA"
    who = item.customer.legal_name if item.customer else "cliente non riconosciuto"
    with st.expander(f"[{label}] {tx.booking_date:%d/%m/%Y} — {eur(tx.amount)} — {who}"):
        st.markdown("**Ordinante** (testo della banca):")
        untrusted(f"{tx.payer_name or '-'}\nCausale: {tx.description or '-'}")
        st.caption(f"Movimento {tx.id} · regola {res.rule}"
                   + (f" · motivo: {res.reason}" if res.reason else ""))  # fmt: skip
        if item.proposals:
            st.dataframe([{"Fattura": n, "Rata": seq, "Importo": eur(a.amount),
                           "Confidenza": a.confidence} for a, n, seq in item.proposals],
                         hide_index=True, use_container_width=True)  # fmt: skip
            a, b = st.columns(2)
            if a.button("✅ Conferma la proposta", key=f"conf{tx.id}", disabled=not c.can_act):
                act(c, lambda: manual.confirm(mctx(c), tx.id), f"Movimento {tx.id} confermato")
            with b.form(f"rej{tx.id}"):
                why = st.text_input("Motivo del rifiuto")
                if st.form_submit_button("Rifiuta", disabled=not c.can_act):
                    act(c, lambda: manual.reject(mctx(c), tx.id, why),
                        f"Proposta rifiutata: movimento {tx.id} in coda")  # fmt: skip
        tabs = st.tabs(["Abbina a mano", "Non pertinente"])
        with tabs[0]:
            if item.proposals:
                st.caption("Per abbinare a mano rifiuta prima la proposta.")
            else:
                manual_match(c, item)
        with tabs[1]:
            with st.form(f"ign{tx.id}"):
                why = st.text_input("Perché non paga fatture (es. vendita rottami)")
                if st.form_submit_button("Segna come non pertinente", disabled=not c.can_act):
                    act(c, lambda: manual.ignore(mctx(c), tx.id, why),
                        f"Movimento {tx.id} escluso")  # fmt: skip


def render() -> None:
    c = ctx()
    st.title("Riconciliazione")
    queue = reconciliation_queue(c.session, c.tenant, until=c.day)
    proposed = sum(1 for i in queue if i.result.outcome == "proposed")
    st.caption(f"Movimenti fino al {c.day:%d/%m/%Y}: {proposed} con proposta, "
               f"{len(queue) - proposed} in coda manuale.")  # fmt: skip
    if not queue:
        st.success("Niente da gestire.")
    for item in queue:
        show_item(c, item)

    suggested = c.session.execute(
        select(CustomerBankAccount, Customer.legal_name)
        .join(Customer, Customer.id == CustomerBankAccount.customer_id)
        .where(CustomerBankAccount.tenant_id == c.tenant.id,
               CustomerBankAccount.status == BankAccountStatus.SUGGESTED)
    ).all()  # fmt: skip
    if suggested:
        st.subheader("IBAN suggeriti da confermare")
        for row, name in suggested:
            cols = st.columns([4, 1, 1])
            cols[0].write(f"{row.iban} → {name}")
            cols[0].caption(row.note or "")
            if cols[1].button("Conferma", key=f"ib+{row.id}", disabled=not c.can_act):
                act(c, lambda r=row: manual.decide_iban(mctx(c), r.id, True), "IBAN confermato")
            if cols[2].button("Rifiuta", key=f"ib-{row.id}", disabled=not c.can_act):
                act(c, lambda r=row: manual.decide_iban(mctx(c), r.id, False), "IBAN rifiutato")

    with st.expander("Annulla un abbinamento confermato"):
        with st.form("cancel"):
            tx_id = st.number_input("Numero del movimento", min_value=1, step=1)
            why = st.text_input("Motivo")
            if st.form_submit_button("Annulla l'abbinamento", disabled=not c.can_act):
                act(c, lambda: manual.cancel(manual.Context.make(c.session, c.tenant, c.user),
                                             int(tx_id), why),
                    "Abbinamento annullato")  # fmt: skip
