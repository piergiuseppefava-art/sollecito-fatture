"""Giornata: i passi del lavoro quotidiano, in ordine, ognuno con il suo stato ed esito."""

from datetime import date

import streamlit as st
from sqlalchemy import func, select

from app import pipeline
from app.dunning.engine import EFFECTIVE
from app.models import BankTransaction, DunningAction, Event, Message, ReconciliationResult
from app.models.enums import ActionStatus, MessageStatus
from app.reconciliation.bank_data import (
    RELEASE_REASONS,
    bank_data_status,
    coverage,
    open_blocks,
    queued_payments,
    release_block,
    riba_awaiting_outcome,
)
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
from dashboard import ui
from dashboard.common import CATEGORY_LABELS, act, ctx, eur, pending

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


RULES = {  # come è stato abbinato un movimento, in parole
    "numero_importo": "numero di fattura e importo",
    "numero_acconto": "acconto su una fattura",
    "cliente_rata": "cliente riconosciuto e importo di una rata",
    "riba_insoluta": "Ri.Ba. tornata insoluta",
    "uscita": "pagamento in uscita",
    "tipo_operazione": "spesa o commissione della banca",
    "importo_in_tolleranza": "importo quasi uguale a una rata",
}
CHIPS = [  # esito, etichetta, tono
    ("matched", "abbinati da soli", "ok"),
    ("linked", "collegati (insoluti, storni)", "info"),
    ("ignored", "non pertinenti (uscite, spese)", ""),
    ("proposed", "da confermare", "warn"),
    ("queued", "da abbinare a mano", "warn"),
    ("reversed", "stornati", "info"),
    ("refunded", "restituiti", "info"),
]


def today_movements(c) -> list:
    return c.session.execute(
        select(BankTransaction, ReconciliationResult)
        .join(ReconciliationResult,
              (ReconciliationResult.tenant_id == BankTransaction.tenant_id)
              & (ReconciliationResult.bank_transaction_id == BankTransaction.id))
        .where(BankTransaction.tenant_id == c.tenant.id, BankTransaction.booking_date == c.day)
        .order_by(BankTransaction.id)
    ).all()  # fmt: skip


def step(n: int, key: str, title: str, text: str, status: str):
    """Scheda di un passo; `key` dice se è il prossimo da fare (evidenziato)."""
    box = st.container(key=f"card-step{n}-{key}")
    box.html(ui.step_html(n, title, text, status))
    return box


def link(name: str, label: str, key: str) -> None:
    page = st.session_state.get("_pages", {}).get(name)
    if page is not None:
        with st.container(key=f"cta-{key}"):
            st.page_link(page, label=label)


def render() -> None:
    c = ctx()
    p = pending(c)
    last = last_engine_day(c)
    engine_done = last == c.day.isoformat()
    missing = c.session.scalar(
        select(func.count(DunningAction.id)).where(
            DunningAction.tenant_id == c.tenant.id,
            DunningAction.kind != "task",
            DunningAction.message_id.is_(None),
            DunningAction.status.in_([ActionStatus.PENDING_APPROVAL, ActionStatus.APPROVED]),
        )
    )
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
    status = {
        1: "done" if not p.statements else "todo",
        2: "done" if engine_done else ("todo" if not p.statements else "wait"),
        3: "todo" if p.approvals else ("done" if engine_done else "wait"),
        4: "todo" if ready else ("done" if engine_done and not p.approvals else "wait"),
        5: "todo" if p.replies else "any",
    }
    first = next((n for n, s in status.items() if s == "todo"), None)
    keys = {n: ("todo" if n == first else "later" if s == "todo" else s)
            for n, s in status.items()}  # fmt: skip

    ui.header(f"Giornata · {ui.long_date(c.day)}", "Il lavoro di oggi.",
              "Cinque passi, dall'alto in basso.")  # fmt: skip
    ui.need_name(c)

    with step(
        1,
        keys[1],
        "Carica l'estratto conto",
        "Il file della banca di oggi: il sistema abbina da solo i pagamenti alle fatture, "
        "anche acconti e Ri.Ba. insolute. Quando non è sicuro, chiede.",
        status[1],
    ):
        statement_step(c)

    with step(2, keys[2], "Prepara i solleciti di oggi",
              "Il sistema guarda chi è in ritardo e prepara il passo giusto: promemoria, "
              "sollecito, telefonata. Scrive anche le email. Non parte niente senza di te.",
              status[2]):  # fmt: skip
        st.caption(f"Ultima volta: {last_label(last, c.day)}")
        if st.button("Prepara i solleciti di oggi", disabled=not c.can_act, type="primary"):
            act(c, lambda: prepare(c), lambda msg: msg)
        if missing:
            if st.button(f"Genera i testi mancanti ({missing})", disabled=not c.can_act):

                def compose():
                    done, errors = pipeline.compose_messages(c.session, c.cfg, c.tenant)
                    if errors:
                        raise ValueError("; ".join(errors))
                    return sum(done.values())

                act(c, compose, lambda n: f"Testi generati: {n}")

    with step(3, keys[3], "Controlla e approva",
              "Leggi le email preparate, correggile se serve e approvale una per una.",
              status[3]):  # fmt: skip
        if p.approvals:
            st.html(ui.chips_html([(str(p.approvals), "da approvare", "warn")]))
            link("approvazioni", "Apri le approvazioni →", "approvals")
        else:
            st.caption("Niente da approvare." if engine_done else "Prima il passo 2.")

    with step(4, keys[4], "Invia le email approvate",
              "Prima di inviare il sistema ricontrolla che nessuno abbia pagato nel frattempo.",
              status[4]):  # fmt: skip
        send_step(c, ready)

    with step(5, keys[5], "Leggi le risposte dei clienti",
              "Le risposte arrivate vengono lette e classificate con l'AI: promesse, "
              "contestazioni, «ho già pagato». Le decisioni importanti restano a te.",
              status[5]):  # fmt: skip
        replies_step(c, p.replies)


def last_label(last: str | None, day) -> str:
    if last is None:
        return "mai"
    d = date.fromisoformat(last)
    return "oggi" if d == day else f"{d:%d/%m/%Y}"


def prepare(c):
    """Motore del giorno e testi delle azioni nuove (gli errori dei testi non fermano il motore).

    Restituisce il messaggio per l'utente: quante azioni aspettano lui e quante partono da sole
    (i livelli senza approvazione, come preavvisi e ringraziamenti)."""
    r = pipeline.run_engine(c.session, c.cfg, c.tenant, c.day)
    if r.blocked:
        return f"Oggi non si sollecita: {r.blocked}"
    _, errors = pipeline.compose_messages(c.session, c.cfg, c.tenant)
    statuses = c.session.scalars(
        select(DunningAction.status).where(DunningAction.id.in_(r.created))
    ).all() if r.created else []  # fmt: skip
    return prepared(sum(s == ActionStatus.PENDING_APPROVAL for s in statuses),
                    len(statuses), errors)  # fmt: skip


def prepared(to_approve: int, total: int, errors: list[str]) -> str:
    if not total:
        text = "Nessuna azione nuova per oggi"
    else:
        parts = []
        if to_approve:
            parts.append(f"{to_approve} {'azione' if to_approve == 1 else 'azioni'} da approvare")
        if auto := total - to_approve:
            parts.append(f"{auto} {'avviso pronto' if auto == 1 else 'avvisi pronti'} da inviare "
                         "senza approvazione")  # fmt: skip
        text = "Pronte: " + " e ".join(parts)
    return text + (f". Testi non generati: {'; '.join(errors)}" if errors else "")


def statement_step(c) -> None:
    bank_warnings(c)
    cov = coverage(c.session, c.cfg, c.tenant)
    rows = []
    for a in c.cfg.bank_accounts:
        until = cov.get(a.key)
        state = "da caricare" if until is None or until < c.day else "aggiornato ✓"
        rows.append([f"{a.bank_name} · …{a.iban[-4:]}",
                     f"{until:%d/%m/%Y}" if until else "mai", state])  # fmt: skip
    st.html(ui.table_html(["Conto", "Aggiornato al", ""], rows, right=2))
    moves = today_movements(c)
    if moves:
        counts = {}
        for _, res in moves:
            counts[res.outcome] = counts.get(res.outcome, 0) + 1
        chips = [(str(len(moves)), "movimenti di oggi", "")]
        chips += [(str(counts[o]), label, tone) for o, label, tone in CHIPS if counts.get(o)]
        st.html(ui.chips_html(chips))
        if counts.get("proposed") or counts.get("queued"):
            link("riconciliazione", "Verifica i movimenti incerti →", "reconciliation")
        with st.expander("Vedi i movimenti di oggi"):
            st.dataframe([{"Ordinante": tx.payer_name or "-", "Importo": eur(tx.amount),
                           "Esito": OUTCOMES.get(res.outcome, res.outcome),
                           "Come": RULES.get(res.rule, res.rule.replace("_", " "))}
                          for tx, res in moves], hide_index=True, width="stretch")  # fmt: skip
    accounts = {a.key: f"{a.bank_name} (…{a.iban[-4:]})" for a in c.cfg.bank_accounts}
    done = all(r[2] != "da caricare" for r in rows)
    box = st.expander("Carica un altro estratto") if done else st.container()
    with box, st.form("estratto", clear_on_submit=True):
        files = st.file_uploader("File della banca (CSV o camt.053 XML)", type=["csv", "xml"],
                                 accept_multiple_files=True)  # fmt: skip
        left, right = st.columns(2)
        account = left.selectbox("Conto", [None, *accounts],
                                 format_func=lambda k: "riconosci dal nome del file" if k is None
                                 else accounts[k])  # fmt: skip
        until = right.date_input("Aggiornato al (se il file non lo dice)", value=None,
                                 format="DD/MM/YYYY")  # fmt: skip
        go = st.form_submit_button("Importa e riconcilia", disabled=not c.can_act,
                                   type="primary")  # fmt: skip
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


def send_step(c, ready: int) -> None:
    problem = real_sending_problem(c.cfg)
    where = ("casella di prova (Mailpit): nessuna email vera" if problem
             else "i clienti: email vere")  # fmt: skip
    st.html(ui.chips_html([(str(ready), "email pronte", "info" if ready else ""),
                           ("→", where, "")]))  # fmt: skip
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
    volume = Outbox(c.session, c.cfg, c.tenant, None).volume_problem(c.day, ready)
    confirmed = False
    if volume:
        st.warning(f"Limite di sicurezza: {volume}.")
        confirmed = st.checkbox(f"Ho controllato: confermo l'invio di {ready} messaggi")
    send, stop = st.columns([1, 1])
    if send.button("Ricontrolla e invia", disabled=not c.can_act or not ready or bool(paused),
                   type="primary"):  # fmt: skip

        def run():
            r = pipeline.send_messages(c.session, c.cfg, c.tenant, c.day, sender_from_env(),
                                       confirmed_by=c.user if confirmed else None)  # fmt: skip
            if r.error:
                raise ValueError(f"invio interrotto: {r.error}")
            return r

        act(c, run, lambda r: f"Inviate {sum(r.sent.values())} email"
            + (f"; superate {sum(r.superseded.values())}" if r.superseded else "")
            + (f"; tornate in approvazione {r.returned}" if r.returned else "")
            + (f"; oggi non si invia: {r.not_allowed}" if r.not_allowed else ""))  # fmt: skip
    if not paused:
        with stop.popover("Sospendi tutti gli invii"):
            why = st.text_input("Motivo", key="motivo-sospensione")
            if st.button("Sospendi gli invii", disabled=not c.can_act or not why.strip()):
                act(c, lambda: pause_sending(c.session, c.tenant, c.user, why.strip(), c.day),
                    lambda _: "Invii sospesi: non parte nulla fino alla ripresa")  # fmt: skip


def replies_step(c, waiting: int) -> None:
    if waiting:
        st.html(ui.chips_html([(str(waiting), "risposte da leggere", "warn")]))
    cost = (
        ""
        if not c.cfg.replies.enabled
        else (f" Classificazione con {c.cfg.replies.model}: circa 0,2–0,5 centesimi a risposta.")
    )
    tip = "Legge le risposte arrivate e le classifica con Claude." + cost
    go, more = st.columns([1, 1])
    if go.button("Ricevi e classifica", disabled=not c.can_act, help=tip, type="primary"):

        def receive():
            try:
                pipeline.delivery_outcomes(c.session, c.cfg, c.tenant, c.day)
                return pipeline.receive_replies(c.session, c.day, sender_from_env())
            except OSError as exc:
                raise ValueError(f"Mailpit non raggiungibile: {exc}") from exc

        act(c, receive, lambda r: f"Nuove risposte: {r[0] or 'nessuna'}; classificate "
            f"{len(r[1])}: " + ", ".join(sorted({CATEGORY_LABELS.get(x.category or "",
                                                 x.category or "non classificata")
                                                 for x in r[1]})))  # fmt: skip
    with more:
        if waiting:
            link("risposte", "Apri le risposte →", "replies")
