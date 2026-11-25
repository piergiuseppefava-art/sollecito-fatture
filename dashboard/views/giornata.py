"""Giornata: i passi del lavoro quotidiano, in ordine, ognuno con il suo esito."""

import streamlit as st
from sqlalchemy import func, select

from app import pipeline
from app.dunning.engine import EFFECTIVE
from app.models import DunningAction, Event, Message
from app.models.enums import ActionStatus, MessageDirection, MessageStatus
from app.reconciliation.bank_data import (
    RELEASE_REASONS,
    bank_data_status,
    open_blocks,
    queued_payments,
    release_block,
    riba_awaiting_outcome,
)
from app.replies.inbound import mailpit_api
from app.sending.delivery import delivery_warnings
from app.sending.dispatcher import (
    Outbox,
    pause_reason,
    pause_sending,
    resolve_sending,
    resume_sending,
    unverified_sends,
)
from app.sending.transport import real_sending_problem, sender_from_env
from dashboard.common import act, ctx

OUTCOMES = {"matched": "abbinati", "proposed": "proposti", "queued": "in coda",
            "ignored": "non pertinenti", "reversed": "stornati", "refunded": "restituiti",
            "linked": "collegati"}  # fmt: skip


def last_engine_day(c) -> str | None:
    return c.session.scalar(
        select(func.max(Event.payload["data"].astext)).where(
            Event.tenant_id == c.tenant.id, Event.event_type == "dunning_run"
        )
    )


def bank_warnings(c) -> None:
    """Estratti non aggiornati (oggi non si sollecita) e incassi in coda (clienti sospesi)."""
    status = bank_data_status(c.session, c.cfg, c.tenant, c.day)
    if status.problem:
        st.error(f"Oggi non si sollecita e non si invia nulla: {status.problem}. Caricare "
                 "gli estratti mancanti (passo 1), poi rieseguire.")  # fmt: skip
    for block in open_blocks(c.session, c.tenant):
        with st.form(f"sblocco-{block.id}"):
            st.error(f"Estratto di {block.payload['conto']} non coerente: {block.reason}.")
            why = st.selectbox(
                "Motivo dello sblocco",
                list(RELEASE_REASONS),
                format_func=RELEASE_REASONS.get,
                key=f"motivo-{block.id}",
            )
            note = st.text_input("Nota (obbligatoria)", key=f"nota-{block.id}")
            if st.form_submit_button("Sblocca", disabled=not c.can_act):
                act(c, lambda b=block, w=why, n=note: release_block(
                        c.session, c.tenant, b.id, c.user, w, n, c.day),
                    lambda _: "Estratto sbloccato: il motivo resta nel registro")  # fmt: skip
    queued = queued_payments(c.session, c.tenant, c.day)
    if queued:
        names = ", ".join(sorted({cust.legal_name for _, cust in queued if cust}))
        held = (
            f"finché non si decide, niente solleciti a {names}"
            if names
            else ("nessun cliente ipotizzato, nessun sollecito sospeso")
        )
        st.warning(f"{len(queued)} incassi in coda di riconciliazione (pagina Riconciliazione): "
                   f"{held}.")  # fmt: skip
    riba = riba_awaiting_outcome(c.session, c.cfg, c.tenant, c.day)
    if riba:
        docs = ", ".join(sorted({f"{x.number} ({x.due_date:%d/%m})" for x in riba}))
        st.warning(f"{len(riba)} Ri.Ba. scadute da più di {c.cfg.dunning.riba_outcome_days} "
                   f"giorni senza esito della banca: non si sollecitano finché la banca non "
                   f"comunica l'insoluto. Verificare con la banca: {docs}.")  # fmt: skip


def delivery_box(c) -> None:
    """Esiti del servizio reale che chiedono una persona: allarmi, spam, respinti."""
    w = delivery_warnings(c.session, c.tenant, c.day)
    for alarm in w.alarms:
        st.error(f"Rimbalzi: {alarm}.")
    for h in w.complaints:
        st.error(f"Segnalato come spam — cliente {h.customer_id}: {h.note}. Il cliente è "
                 "bloccato: dopo la verifica, sbloccarlo dalla pagina Clienti.")  # fmt: skip
    if w.bounced:
        st.warning(f"{len(w.bounced)} solleciti non consegnati negli ultimi 30 giorni: "
                   "correggere l'indirizzo del cliente (pagina Clienti) e rimandare.")  # fmt: skip
        for m in w.bounced:
            st.caption(f"messaggio {m.id} a {', '.join(m.to_addresses or [])}: {m.subject}")


def render() -> None:
    c = ctx()
    st.title("Giornata")
    st.caption(f"Data di lavoro: {c.day:%d/%m/%Y}. Ordine consigliato: dall'alto in basso.")
    bank_warnings(c)

    st.subheader("1. Estratto conto del giorno")
    accounts = {a.key: f"{a.key} — {a.bank_name} ({a.iban[-4:]})" for a in c.cfg.bank_accounts}
    with st.form("estratto", clear_on_submit=True):
        files = st.file_uploader("Estratti della banca (CSV o camt.053 XML)", type=["csv", "xml"],
                                 accept_multiple_files=True)  # fmt: skip
        account = st.selectbox("Conto", [None, *accounts],
                               format_func=lambda k: "riconosci dal nome del file" if k is None
                               else accounts[k])  # fmt: skip
        until = st.date_input("Estratto aggiornato al (se il file non lo dice)", value=None,
                              format="DD/MM/YYYY")  # fmt: skip
        go = st.form_submit_button("Importa e riconcilia", disabled=not c.can_act)
    if go and files:

        def run():
            out = []
            for f in files:
                res, rec = pipeline.import_bank_statement(c.session, c.cfg, c.tenant, f.name,
                                                       f.getvalue(), account, until)  # fmt: skip
                out.append((f.name, res, rec))
            return out

        def summary(out) -> str:
            parts = []
            for name, res, rec in out:
                outcomes = ", ".join(f"{OUTCOMES.get(str(k), str(k))} {v}"
                                     for k, v in rec.by_outcome.items())  # fmt: skip
                upto = (
                    f" (aggiornato al {res.statement_until:%d/%m})" if res.statement_until else ""
                )
                new = res.counts.get("movimenti", 0)
                parts.append(f"{name}: {res.status}{upto}, {new} movimenti nuovi; "
                             f"riconciliazione: {outcomes or 'niente da fare'}")  # fmt: skip
            return " · ".join(parts)

        act(c, run, summary)

    st.subheader("2. Motore dei solleciti")
    last = last_engine_day(c)
    st.write(f"Ultimo giorno lavorato dal motore: **{last or 'mai'}**")
    if st.button("Esegui il motore per oggi", disabled=not c.can_act):
        act(c, lambda: pipeline.run_engine(c.session, c.cfg, c.tenant, c.day),
            lambda r: f"Motore del {c.day:%d/%m}: non ha lavorato — {r.blocked}" if r.blocked
            else f"Motore del {c.day:%d/%m}: azioni {dict(r.actions)}, pratiche aperte "
                 f"{r.opened}, chiuse {dict(r.closed)}, superate {r.superseded}")  # fmt: skip
    pending = c.session.scalar(
        select(func.count(DunningAction.id)).where(
            DunningAction.tenant_id == c.tenant.id,
            DunningAction.status == ActionStatus.PENDING_APPROVAL,
        )
    )
    st.write(f"Azioni in attesa di approvazione: **{pending}** (pagina Approvazioni)")

    st.subheader("3. Testi")
    missing = c.session.scalar(
        select(func.count(DunningAction.id)).where(
            DunningAction.tenant_id == c.tenant.id,
            DunningAction.kind != "task",
            DunningAction.message_id.is_(None),
            DunningAction.status.in_([ActionStatus.PENDING_APPROVAL, ActionStatus.APPROVED]),
        )
    )
    st.write(f"Azioni senza testo: **{missing}**")
    if st.button("Genera i testi", disabled=not c.can_act or not missing):

        def compose():
            done, errors = pipeline.compose_messages(c.session, c.cfg, c.tenant)
            if errors:
                raise ValueError("; ".join(errors))
            return sum(done.values())

        act(c, compose, lambda n: f"Testi generati: {n}")

    st.subheader("4. Invio")
    ready = c.session.scalar(
        select(func.count(DunningAction.id))
        .join(Message, Message.id == DunningAction.message_id)
        .where(
            DunningAction.tenant_id == c.tenant.id,
            DunningAction.status.in_(EFFECTIVE),
            Message.status == MessageStatus.DRAFT,
            Message.channel == "email",
        )
    )
    problem = real_sending_problem(c.cfg)
    where = f"Mailpit ({mailpit_api()})" if problem else "Brevo: email vere ai clienti"
    st.write(f"Messaggi approvati pronti: **{ready}** — vanno in {where}")
    delivery_box(c)
    for m in unverified_sends(c.session, c.tenant):
        st.warning(f"Messaggio {m.id} a {', '.join(m.to_addresses or [])}: l'invio si è "
                   "interrotto e non riparte da solo. Controllare nella posta inviata se è "
                   "partito.")  # fmt: skip
        yes, no = st.columns(2)
        for col, sent, label in ((yes, True, "È partito"), (no, False, "Non è partito: rimanda")):
            if col.button(label, key=f"verifica-{m.id}-{sent}", disabled=not c.can_act):
                act(c, lambda m=m, sent=sent: resolve_sending(
                        c.session, c.tenant, m.id, c.user, sent=sent, on=c.day),
                    lambda r: f"Messaggio {r.id}: {r.status}")  # fmt: skip
    paused = pause_reason(c.session, c.tenant)
    if paused:
        st.error(f"{paused}. Non parte nulla finché non si riprendono.")
        if st.button("Riprendi gli invii", disabled=not c.can_act):
            act(c, lambda: resume_sending(c.session, c.tenant, c.user, c.day),
                lambda _: "Invii ripresi")  # fmt: skip
    else:
        with st.expander("Sospendi gli invii (interruttore)"):
            why = st.text_input("Motivo", key="motivo-sospensione")
            if st.button("Sospendi gli invii", disabled=not c.can_act or not why.strip()):
                act(c, lambda: pause_sending(c.session, c.tenant, c.user, why.strip(), c.day),
                    lambda _: "Invii sospesi: non parte nulla fino alla ripresa")  # fmt: skip
    volume = Outbox(c.session, c.cfg, c.tenant, None).volume_problem(c.day, ready)
    confirmed = False
    if volume:
        st.warning(f"Limite di sicurezza: {volume}.")
        confirmed = st.checkbox(f"Ho controllato: confermo l'invio di {ready} messaggi")
    if st.button("Ricontrolla e invia", disabled=not c.can_act or not ready or bool(paused)):

        def send():
            r = pipeline.send_messages(c.session, c.cfg, c.tenant, c.day, sender_from_env(),
                                       confirmed_by=c.user if confirmed else None)  # fmt: skip
            if r.error:
                raise ValueError(f"invio interrotto: {r.error}")
            return r

        act(c, send, lambda r: f"Inviati {sum(r.sent.values())} {dict(r.sent)}"
            + (f"; superati {dict(r.superseded)}" if r.superseded else "")
            + (f"; tornati in approvazione {r.returned}" if r.returned else "")
            + (f"; oggi non si invia: {r.not_allowed}" if r.not_allowed else ""))  # fmt: skip

    st.subheader("5. Risposte dei clienti")
    waiting = c.session.scalar(
        select(func.count(Message.id)).where(
            Message.tenant_id == c.tenant.id,
            Message.direction == MessageDirection.INBOUND,
            Message.status == MessageStatus.TO_REVIEW,
        )
    )
    st.write(f"Risposte in coda manuale: **{waiting}** (pagina Risposte)")
    cost = (
        ""
        if not c.cfg.replies.enabled
        else (f" Classificazione con {c.cfg.replies.model}: circa 0,2–0,5 centesimi a risposta.")
    )
    tip = "Legge le risposte da Mailpit e le classifica con Claude." + cost
    if st.button("Ricevi e classifica", disabled=not c.can_act, help=tip):

        def receive():
            try:
                pipeline.delivery_outcomes(c.session, c.cfg, c.tenant, c.day)
                return pipeline.receive_replies(c.session, c.day, sender_from_env())
            except OSError as exc:
                raise ValueError(f"Mailpit non raggiungibile: {exc}") from exc

        act(c, receive, lambda r: f"Lette da Mailpit: {r[0] or 'nessuna nuova'}; classificate "
            f"{len(r[1])}: " + ", ".join(sorted({x.category or 'non classificata'
                                                 for x in r[1]})))  # fmt: skip
