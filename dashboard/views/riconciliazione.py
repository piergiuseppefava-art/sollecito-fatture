"""Coda riconciliazione: movimenti in coda manuale o con un abbinamento proposto."""

from decimal import Decimal
from html import escape

import streamlit as st
from sqlalchemy import select

from app.models import Customer, CustomerBankAccount
from app.models.enums import BankAccountStatus
from app.pipeline import reconciliation_queue
from app.receivables.aging import installment_lines
from app.reconciliation import manual
from dashboard import ui
from dashboard.common import act, back_to_today, ctx, eur, pager, pager_nav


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


MATCH_BY = {  # come è stato riconosciuto il cliente
    "iban": "dall'IBAN",
    "nome": "dal nome",
    "nome_troncato": "dal nome",
    "fattura": "dal numero di fattura",
    "persona": "dalla persona",
}


def show_item(c, item, more: bool = False) -> None:
    tx, res = item.tx, item.result
    proposed = res.outcome == "proposed"
    who = item.customer.legal_name if item.customer else "Cliente non riconosciuto"
    pills = [("Da confermare", "warn") if proposed else ("Da abbinare a mano", "warn")]
    if item.customer and res.customer_match:
        pills.append((f"cliente riconosciuto {MATCH_BY.get(res.customer_match, '')}".strip(),
                      "info"))  # fmt: skip
    with st.container(key=f"card-tx{tx.id}"):
        st.html(ui.item_head_html(f"Movimento del {tx.booking_date:%d/%m/%Y}", who, pills,
                                  eur(tx.amount)))  # fmt: skip
        # Testo scritto dalla banca e da chi paga: solo come testo (escape), mai markdown.
        st.html(f'<div class="sl-bank"><span>Dalla banca</span>{escape(tx.payer_name or "-")}'
                f" · {escape(tx.description or '-')}</div>")  # fmt: skip
        why = res.reason or ("nessuna fattura corrisponde con sicurezza" if not proposed else "")
        if why:
            st.html(f'<div class="sl-why"><b>Perché chiede a te:</b> {escape(why)}</div>')
        if item.proposals:
            st.html(ui.section_html("Proposta.", "Il pagamento andrebbe su:")
                    + ui.table_html(["Fattura", "Rata", "Importo"],
                                    [[n, str(seq), eur(a.amount)] for a, n, seq in item.proposals],
                                    right=1))  # fmt: skip
            ok, _, out = st.columns([1.9, 1.6, 1.9])
            label = "✅ Conferma e passa al prossimo" if more else "✅ Conferma"
            if ok.button(label, key=f"conf{tx.id}", disabled=not c.can_act, type="primary",
                         width="stretch"):  # fmt: skip
                act(c, lambda: manual.confirm(mctx(c), tx.id), f"Movimento {tx.id} confermato")
            with out.popover("Rifiuta o escludi", width="stretch"):
                no, ignore = st.tabs(["Rifiuta la proposta", "Non paga fatture"])
            with no, st.form(f"rej{tx.id}"):
                st.caption("Il movimento torna in coda e si abbina a mano.")
                why = st.text_input("Motivo del rifiuto", key=f"rejwhy{tx.id}")
                if st.form_submit_button("Rifiuta la proposta", disabled=not c.can_act):
                    act(c, lambda: manual.reject(mctx(c), tx.id, why),
                        f"Proposta rifiutata: movimento {tx.id} in coda")  # fmt: skip
        else:
            st.html(ui.section_html("Abbina a mano.", "Scegli cliente e rate pagate."))
            manual_match(c, item)
            _, out = st.columns([3.5, 1.9])
            ignore = out.popover("Non paga fatture", width="stretch")
        with ignore, st.form(f"ign{tx.id}"):
            why = st.text_input("Perché non paga fatture (es. vendita rottami)", key=f"why{tx.id}")
            if st.form_submit_button(
                "Segna come non pertinente", disabled=not c.can_act, key=f"ignbtn{tx.id}"
            ):
                act(c, lambda: manual.ignore(mctx(c), tx.id, why), f"Movimento {tx.id} escluso")


def render() -> None:
    c = ctx()
    queue = reconciliation_queue(c.session, c.tenant, until=c.day)
    n = len(queue)
    with st.container(key="column"):
        back_to_today()
        if n:
            ui.header(
                f"Riconciliazione · {ui.long_date(c.day)}",
                f"{n} {'movimento' if n == 1 else 'movimenti'} da verificare.",
                "Quando non è sicuro, il sistema chiede a te.",
            )
            ui.need_name(c)
            pos = pager("riconciliazione", n, "Da verificare")
            for item in queue if pos is None else [queue[pos]]:
                show_item(c, item, more=n > 1)
            pager_nav("riconciliazione", n, pos)
        else:
            ui.header(
                f"Riconciliazione · {ui.long_date(c.day)}",
                "Tutto in ordine.",
                "Nessun movimento da verificare: gli incassi sono abbinati.",
            )
            ui.need_name(c)
        others(c)


def others(c) -> None:
    """IBAN nuovi da confermare e annullamento di un abbinamento: sotto la coda."""
    suggested = c.session.execute(
        select(CustomerBankAccount, Customer.legal_name)
        .join(Customer, Customer.id == CustomerBankAccount.customer_id)
        .where(CustomerBankAccount.tenant_id == c.tenant.id,
               CustomerBankAccount.status == BankAccountStatus.SUGGESTED)
    ).all()  # fmt: skip
    if suggested:
        ui.section("IBAN da confermare.", "Conti nuovi visti nei pagamenti dei clienti.")
        for row, name in suggested:
            cols = st.columns([4, 1, 1])
            cols[0].write(f"{row.iban} → {name}")
            cols[0].caption(row.note or "")
            if cols[1].button("Conferma", key=f"ib+{row.id}", disabled=not c.can_act):
                act(c, lambda r=row: manual.decide_iban(mctx(c), r.id, True), "IBAN confermato")
            if cols[2].button("Rifiuta", key=f"ib-{row.id}", disabled=not c.can_act):
                act(c, lambda r=row: manual.decide_iban(mctx(c), r.id, False), "IBAN rifiutato")

    with st.expander("Annulla un abbinamento già confermato"):
        with st.form("cancel"):
            tx_id = st.number_input("Numero del movimento", min_value=1, step=1)
            why = st.text_input("Motivo")
            if st.form_submit_button("Annulla l'abbinamento", disabled=not c.can_act):
                act(c, lambda: manual.cancel(manual.Context.make(c.session, c.tenant, c.user),
                                             int(tx_id), why),
                    "Abbinamento annullato")  # fmt: skip
