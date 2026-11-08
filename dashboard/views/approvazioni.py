"""Coda di approvazione: solleciti, attività e avvisi proposti, con anteprima del testo."""

from datetime import timedelta

import streamlit as st
from sqlalchemy import select

from app.dunning.engine import approve, discard
from app.dunning.manual import block
from app.messaging.compose import Composer, task_sheet
from app.messaging.edit import edit_message
from app.models import (
    Customer,
    DunningAction,
    DunningActionItem,
    Hold,
    Installment,
    Invoice,
    Message,
)
from app.models.enums import ActionKind, ActionStatus, HoldReason
from dashboard.common import HOLD_LABELS, act, ctx, eur

KIND_LABELS = {"message": "sollecito", "task": "attività", "notice": "avviso", "reminder":
               "preavviso"}  # fmt: skip


def pending(c) -> list[DunningAction]:
    return list(
        c.session.scalars(
            select(DunningAction)
            .where(
                DunningAction.tenant_id == c.tenant.id,
                DunningAction.status == ActionStatus.PENDING_APPROVAL,
            )
            .order_by(DunningAction.planned_on, DunningAction.id)
        )
    )


def items_table(c, action: DunningAction) -> list[dict]:
    rows = c.session.execute(
        select(DunningActionItem, Invoice.number)
        .join(Installment, Installment.id == DunningActionItem.installment_id)
        .join(Invoice, Invoice.id == Installment.invoice_id)
        .where(DunningActionItem.action_id == action.id)
        .order_by(DunningActionItem.due_date)
    ).all()
    return [{"Fattura": n, "Scadenza": it.due_date.strftime("%d/%m/%Y"),
             "Residuo": eur(it.residual), "Ritardo (gg)": it.days_overdue}
            for it, n in rows]  # fmt: skip


def history(c, action: DunningAction) -> list[dict]:
    if action.dunning_case_id is None:
        return []
    rows = c.session.scalars(
        select(DunningAction)
        .where(DunningAction.dunning_case_id == action.dunning_case_id,
               DunningAction.id != action.id)
        .order_by(DunningAction.id)
    )  # fmt: skip
    return [{"Data": a.planned_on.strftime("%d/%m/%Y"), "Livello": a.level, "Stato": a.status,
             "Deciso da": a.decided_by or "", "Nota": a.decision_note or ""}
            for a in rows]  # fmt: skip


def active_holds(c, customer_id: int) -> list[Hold]:
    return list(
        c.session.scalars(
            select(Hold).where(
                Hold.tenant_id == c.tenant.id,
                Hold.customer_id == customer_id,
                Hold.released_at.is_(None),
                Hold.starts_on <= c.day,
                (Hold.expires_on.is_(None)) | (Hold.expires_on >= c.day),
            )
        )
    )


def show_action(c, action: DunningAction) -> None:
    customer = c.session.get(Customer, action.customer_id)
    kind = KIND_LABELS.get(action.kind, action.kind)
    title = (f"{customer.legal_name} — {kind} {action.level} — {eur(action.total)}"
             + (f" — ⚠ {', '.join(action.issues)}" if action.issues else ""))  # fmt: skip
    with st.expander(title):
        info = f"Azione {action.id}, proposta per il {action.planned_on:%d/%m/%Y}"
        if action.dunning_case_id:
            info += f", pratica {action.dunning_case_id}"
        if action.decision_note:
            info += f". Nota: {action.decision_note}"
        st.caption(info)
        for h in active_holds(c, customer.id):
            st.warning(f"Blocco attivo: {HOLD_LABELS.get(h.reason, h.reason)} dal "
                       f"{h.starts_on:%d/%m/%Y} ({(c.day - h.starts_on).days} giorni)")  # fmt: skip
        st.dataframe(items_table(c, action), hide_index=True, use_container_width=True)
        past = history(c, action)
        if past:
            st.caption("Storia della pratica")
            st.dataframe(past, hide_index=True, use_container_width=True)

        msg = c.session.get(Message, action.message_id) if action.message_id else None
        if action.kind == ActionKind.TASK:
            st.text(task_sheet(c.session, c.cfg, c.tenant, action))
        elif msg is None:
            st.info("Testo non ancora generato.")
            if st.button("Genera il testo", key=f"gen{action.id}", disabled=not c.can_act):
                act(c, lambda: Composer(c.session, c.cfg, c.tenant).compose(action),
                    "Testo generato")  # fmt: skip
        else:
            st.markdown(f"**A:** {', '.join(msg.to_addresses) or '(nessun destinatario)'}"
                        + (f"  **Cc:** {', '.join(msg.cc_addresses)}" if msg.cc_addresses
                           else ""))  # fmt: skip
            st.markdown(f"**Oggetto:** {msg.subject}")
            if msg.attachments:
                st.caption("Allegati: " + ", ".join(a["fattura"] for a in msg.attachments))
            st.code(msg.body_text, language=None, wrap_lines=True)

        cols = st.columns(4)
        if cols[0].button("✅ Approva", key=f"ok{action.id}", disabled=not c.can_act,
                          type="primary"):  # fmt: skip
            act(c, lambda: approve(c.session, c.tenant, action, c.user, c.day),
                f"Azione {action.id} approvata")  # fmt: skip
        tabs = st.tabs(["Modifica", "Rimanda", "Scarta", "Blocca il cliente"])
        with tabs[0]:
            if msg is None or action.kind == ActionKind.TASK:
                st.caption("Si modifica un testo già generato.")
            else:
                with st.form(f"edit{action.id}"):
                    subject = st.text_input("Oggetto", value=msg.subject)
                    body = st.text_area("Testo", value=msg.body_text, height=380)
                    st.caption("Importi, date, fatture e IBAN vengono ricontrollati: se non "
                               "tornano con quelli calcolati il testo non si salva.")  # fmt: skip
                    if st.form_submit_button("Salva il testo", disabled=not c.can_act):
                        act(c, lambda: edit_message(c.session, c.cfg, c.tenant, action, subject,
                                                    body, c.user),
                            "Testo modificato")  # fmt: skip
        with tabs[1]:
            with st.form(f"later{action.id}"):
                days = st.number_input("Rimanda di giorni", min_value=1, max_value=60, value=7)
                why = st.text_input("Motivo", value="rimandato")
                st.caption(f"Il motore la ripropone dal {c.day + timedelta(days=int(days)):%d/%m}"
                           " con i dati di quel giorno.")  # fmt: skip
                if st.form_submit_button("Rimanda", disabled=not c.can_act):
                    act(c, lambda: discard(c.session, c.tenant, c.cfg, action, c.user, why,
                                           c.day, retry_days=int(days)),
                        f"Azione {action.id} rimandata di {int(days)} giorni")  # fmt: skip
        with tabs[2]:
            with st.form(f"no{action.id}"):
                why = st.text_input("Motivo dello scarto")
                if st.form_submit_button("Scarta", disabled=not c.can_act):
                    act(c, lambda: discard(c.session, c.tenant, c.cfg, action, c.user, why, c.day),
                        f"Azione {action.id} scartata")  # fmt: skip
        with tabs[3]:
            with st.form(f"block{action.id}"):
                reasons = [r.value for r in HoldReason]
                reason = st.selectbox("Motivo", reasons, format_func=lambda r: HOLD_LABELS[r])
                note = st.text_input("Nota (obbligatoria)")
                until = st.date_input("Fino al (vuoto = fino a revoca)", value=None,
                                      format="DD/MM/YYYY")  # fmt: skip
                if st.form_submit_button("Blocca e scarta questa azione", disabled=not c.can_act):

                    def run():
                        block(c.session, c.tenant, customer, c.user, note, on=c.day,
                              reason=reason, until=until)  # fmt: skip
                        discard(c.session, c.tenant, c.cfg, action, c.user,
                                f"cliente bloccato: {note}", c.day)  # fmt: skip

                    act(c, run, f"{customer.legal_name} bloccato")


def render() -> None:
    c = ctx()
    st.title("Approvazioni")
    actions = pending(c)
    if not actions:
        st.success("Nessuna azione in attesa di approvazione.")
        return
    st.caption(f"{len(actions)} azioni in attesa. Totale sollecitato: "
               f"{eur(sum(a.total for a in actions if a.kind == ActionKind.MESSAGE))}")  # fmt: skip
    for action in actions:
        show_action(c, action)
