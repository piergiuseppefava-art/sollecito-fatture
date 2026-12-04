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
from dashboard import ui
from dashboard.common import (
    HOLD_LABELS,
    act,
    all_done,
    back_to_today,
    ctx,
    eur,
    pager,
    pager_nav,
    untrusted,
)

KIND_LABELS = {"message": "sollecito", "task": "attività", "notice": "avviso", "reminder":
               "preavviso"}  # fmt: skip
KIND_PLURALS = {"message": "solleciti", "task": "attività", "notice": "avvisi", "reminder":
                "preavvisi"}  # fmt: skip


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


KIND_TONES = {"message": "warn", "reminder": "info", "notice": "ok", "task": "violet"}


def level_name(level: str) -> str:
    """«sollecito_1» → «Sollecito 1», «messa_in_mora» → «Messa in mora» (livelli dal file)."""
    return level.replace("_", " ").capitalize()


def show_action(c, action: DunningAction, more: bool = False) -> None:
    customer = c.session.get(Customer, action.customer_id)
    items = items_table(c, action)
    late = max((r["Ritardo (gg)"] for r in items), default=0)
    pills = [(level_name(action.level), KIND_TONES.get(action.kind, "")),
             (KIND_LABELS.get(action.kind, action.kind), "")]  # fmt: skip
    pills += [(f"⚠ {issue}", "warn") for issue in action.issues or []]
    count = f"{len(items)} {'fattura' if len(items) == 1 else 'fatture'}"
    meta = f"{count} · ritardo massimo {late} gg" if late > 0 else count
    msg = c.session.get(Message, action.message_id) if action.message_id else None
    with st.container(key=f"card-action{action.id}"):
        st.html(ui.item_head_html(f"Proposta per il {action.planned_on:%d/%m/%Y}",
                                  customer.legal_name, pills, eur(action.total), meta))  # fmt: skip
        for h in active_holds(c, customer.id):
            st.warning(f"Blocco attivo: {HOLD_LABELS.get(h.reason, h.reason)} dal "
                       f"{h.starts_on:%d/%m/%Y} ({(c.day - h.starts_on).days} giorni)")  # fmt: skip
        if action.decision_note:
            st.caption(f"Nota: {action.decision_note}")
        st.html(ui.table_html(["Fattura", "Scadenza", "Residuo", "Ritardo"],
                              [[r["Fattura"], r["Scadenza"], r["Residuo"],
                                f"{r['Ritardo (gg)']} gg"] for r in items], right=2))  # fmt: skip

        if action.kind == ActionKind.TASK:
            with st.expander("Scheda per la telefonata (referenti, fatture, storico)"):
                untrusted(task_sheet(c.session, c.cfg, c.tenant, action))
        elif msg is None:
            st.info("Testo non ancora generato.")
            if st.button("Genera il testo", key=f"gen{action.id}", disabled=not c.can_act):
                act(c, lambda: Composer(c.session, c.cfg, c.tenant).compose(action),
                    "Testo generato")  # fmt: skip
        else:
            st.html(ui.mail_html(", ".join(msg.to_addresses) or "(nessun destinatario)",
                                 msg.subject, msg.body_text, ", ".join(msg.cc_addresses or []),
                                 [a["fattura"] for a in msg.attachments or []]))  # fmt: skip

        ok, edit, _, other = st.columns([1.9, 1.3, 0.3, 1.9])
        label = "✅ Approva e passa al prossimo" if more else "✅ Approva"
        if ok.button(label, key=f"ok{action.id}", disabled=not c.can_act, type="primary",
                     width="stretch"):  # fmt: skip
            act(c, lambda: approve(c.session, c.tenant, action, c.user, c.day),
                f"Approvata: {KIND_LABELS.get(action.kind, action.kind)} a "
                f"{customer.legal_name}")  # fmt: skip
        if msg is not None and action.kind != ActionKind.TASK:
            with edit.popover("Modifica il testo", width="stretch"), st.form(f"edit{action.id}"):
                subject = st.text_input("Oggetto", value=msg.subject, key=f"subj{action.id}")
                body = st.text_area("Testo", value=msg.body_text, height=380,
                                    key=f"body{action.id}")  # fmt: skip
                st.caption("Importi, date, fatture e IBAN vengono ricontrollati: se non "
                           "tornano con quelli calcolati il testo non si salva.")  # fmt: skip
                if st.form_submit_button("Salva il testo", disabled=not c.can_act,
                                         key=f"save{action.id}"):  # fmt: skip
                    act(c, lambda: edit_message(c.session, c.cfg, c.tenant, action, subject,
                                                body, c.user),
                        "Testo modificato")  # fmt: skip
        with other.popover("Rimanda, scarta o blocca", width="stretch"):
            later, no, stop = st.tabs(["Rimanda", "Scarta", "Blocca il cliente"])
        with later, st.form(f"later{action.id}"):
            days = st.number_input("Rimanda di giorni", min_value=1, max_value=60, value=7,
                                   key=f"days{action.id}")  # fmt: skip
            why = st.text_input("Motivo", value="rimandato", key=f"laterwhy{action.id}")
            st.caption(f"Il sistema la ripropone dal {c.day + timedelta(days=int(days)):%d/%m}"
                       " con i dati di quel giorno.")  # fmt: skip
            if st.form_submit_button("Rimanda", disabled=not c.can_act, key=f"laterbtn{action.id}"):
                act(c, lambda: discard(c.session, c.tenant, c.cfg, action, c.user, why,
                                       c.day, retry_days=int(days)),
                    f"Rimandata di {int(days)} giorni")  # fmt: skip
        with no, st.form(f"no{action.id}"):
            why = st.text_input("Motivo dello scarto", key=f"nowhy{action.id}")
            if st.form_submit_button("Scarta", disabled=not c.can_act, key=f"nobtn{action.id}"):
                act(c, lambda: discard(c.session, c.tenant, c.cfg, action, c.user, why, c.day),
                    "Azione scartata")  # fmt: skip
        with stop, st.form(f"block{action.id}"):
            reasons = [r.value for r in HoldReason]
            reason = st.selectbox("Motivo", reasons, format_func=lambda r: HOLD_LABELS[r],
                                  key=f"reason{action.id}")  # fmt: skip
            note = st.text_input("Nota (obbligatoria)", key=f"note{action.id}")
            until = st.date_input("Fino al (vuoto = fino a revoca)", value=None,
                                  format="DD/MM/YYYY", key=f"until{action.id}")  # fmt: skip
            if st.form_submit_button("Blocca e scarta questa azione", disabled=not c.can_act):

                def run():
                    block(c.session, c.tenant, customer, c.user, note, on=c.day,
                          reason=reason, until=until)  # fmt: skip
                    discard(c.session, c.tenant, c.cfg, action, c.user,
                            f"cliente bloccato: {note}", c.day)  # fmt: skip

                act(c, run, f"{customer.legal_name} bloccato")
        past = history(c, action)
        if past:
            with st.expander("Storia della pratica"):
                st.dataframe(past, hide_index=True, width="stretch")


def render() -> None:
    c = ctx()
    actions = pending(c)
    with st.container(key="column"):
        back_to_today()
        if not actions:
            ui.header(f"Approvazioni · {ui.long_date(c.day)}", "Niente da approvare.",
                      "Le azioni nuove arrivano da «Prepara i solleciti di oggi».")  # fmt: skip
            all_done()
            return
        n = len(actions)
        ui.header(f"Approvazioni · {ui.long_date(c.day)}",
                  f"{n} {'azione' if n == 1 else 'azioni'} da approvare.",
                  "Leggi, correggi se serve, approva.")  # fmt: skip
        ui.need_name(c)
        pos = pager("approvazioni", n, "Da approvare")
        for action in actions if pos is None else [actions[pos]]:
            show_action(c, action, more=n > 1)
        pager_nav("approvazioni", n, pos)
