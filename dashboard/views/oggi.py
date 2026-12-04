"""Oggi: le cose da fare, in ordine, una riga e un pulsante per ciascuna (pagina iniziale).

Prima ciò che blocca il lavoro, poi la giornata (estratto conto, incassi incerti, solleciti,
approvazioni, invio, risposte), poi «quando vuoi». Sotto, la situazione in tre numeri.
La logica è quella della vecchia pagina Giornata: cambia solo come è messa in pagina.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from html import escape

import streamlit as st
from sqlalchemy import func, select

from app import pipeline
from app.dunning.engine import EFFECTIVE
from app.models import (
    BankTransaction,
    Customer,
    CustomerBankAccount,
    DunningAction,
    Event,
    Message,
    ReconciliationResult,
)
from app.models.enums import ActionStatus, BankAccountStatus, MessageDirection, MessageStatus
from app.reconciliation.bank_data import (
    RELEASE_REASONS,
    bank_data_status,
    coverage,
    open_blocks,
    queued_payments,
    release_block,
    riba_awaiting_outcome,
)
from app.reporting.overview import UNDATED, overview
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
from dashboard.views.andamento import bucket_name, old_share

OUTCOMES = {"matched": "abbinati", "proposed": "proposti", "queued": "in coda",
            "ignored": "non pertinenti", "reversed": "stornati", "refunded": "restituiti",
            "linked": "collegati"}  # fmt: skip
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
NUMBERS = ["una", "due", "tre", "quattro", "cinque", "sei", "sette", "otto", "nove"]


@dataclass
class Task:
    """Una riga della lista: cosa fare, perché, e il pulsante che lo fa (o porta a farlo)."""

    key: str
    title: str
    text: str
    state: str = "todo"  # todo: da fare · wait: dopo un'altra · any: quando vuoi
    page: str | None = None  # pagina dove si fa (collegamento)
    label: str = ""  # testo del pulsante o del collegamento
    run: Callable | None = None  # azione del pulsante (passa da `act`)
    ok: str | Callable = ""  # messaggio dopo l'azione
    body: Callable | None = None  # controlli sotto la riga (modulo dell'estratto, avvisi)


@dataclass
class Plan:
    tasks: list[Task]
    done: list[str]  # già fatto oggi, in una riga di spunte

    @property
    def todo(self) -> list[Task]:
        return [t for t in self.tasks if t.state != "any"]

    @property
    def count(self) -> int:
        return sum(t.state == "todo" for t in self.tasks)


# --- dati -----------------------------------------------------------------------------------


def last_engine_day(c) -> str | None:
    return c.session.scalar(
        select(func.max(Event.payload["data"].astext)).where(
            Event.tenant_id == c.tenant.id, Event.event_type == "dunning_run"
        )
    )


def today_movements(c) -> list:
    return c.session.execute(
        select(BankTransaction, ReconciliationResult)
        .join(ReconciliationResult,
              (ReconciliationResult.tenant_id == BankTransaction.tenant_id)
              & (ReconciliationResult.bank_transaction_id == BankTransaction.id))
        .where(BankTransaction.tenant_id == c.tenant.id, BankTransaction.booking_date == c.day)
        .order_by(BankTransaction.id)
    ).all()  # fmt: skip


def ready_emails(c) -> int:
    return c.session.scalar(
        select(func.count(DunningAction.id))
        .join(Message, Message.id == DunningAction.message_id)
        .where(DunningAction.tenant_id == c.tenant.id, DunningAction.status.in_(EFFECTIVE),
               Message.status == MessageStatus.DRAFT, Message.channel == "email")
    ) or 0  # fmt: skip


def missing_texts(c) -> int:
    return (
        c.session.scalar(
            select(func.count(DunningAction.id)).where(
                DunningAction.tenant_id == c.tenant.id,
                DunningAction.kind != "task",
                DunningAction.message_id.is_(None),
                DunningAction.status.in_([ActionStatus.PENDING_APPROVAL, ActionStatus.APPROVED]),
            )
        )
        or 0
    )


def sent_today(c) -> int:
    return c.session.scalar(
        select(func.count(Message.id))
        .join(DunningAction, DunningAction.message_id == Message.id)
        .where(Message.tenant_id == c.tenant.id, Message.status == MessageStatus.SENT,
               DunningAction.planned_on == c.day)
    ) or 0  # fmt: skip


def words(items: list[str]) -> str:
    """«a», «a e b», «a, b e c»."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " e " + items[-1]


def many(n: int, one: str, more: str) -> str:
    return f"{NUMBERS[n - 1] if n <= len(NUMBERS) else n} {one if n == 1 else more}"


# --- le righe -------------------------------------------------------------------------------


def problems(c, stale: int) -> Task | None:
    """Ciò che ferma il lavoro o chiede una verifica prima del resto (avvisi sparsi, in uno)."""
    status = bank_data_status(c.session, c.cfg, c.tenant, c.day)
    w = delivery_warnings(c.session, c.tenant, c.day)
    found = []
    if status.problem and not stale:
        found.append("dati della banca")
    if open_blocks(c.session, c.tenant):
        found.append("estratto non coerente")
    if riba_awaiting_outcome(c.session, c.cfg, c.tenant, c.day):
        found.append("Ri.Ba. senza esito")
    if w.alarms or w.complaints or w.bounced:
        found.append("email non consegnate")
    if unverified_sends(c.session, c.tenant):
        found.append("invii interrotti")
    if pause_reason(c.session, c.tenant):
        found.append("invii sospesi")
    if not found:
        return None
    return Task("problems", "Prima di tutto, da sistemare",
                f"{words(found).capitalize()}: finché non è a posto, una parte del lavoro è "
                "ferma.", body=lambda: problems_body(c, stale))  # fmt: skip


def plan(c) -> Plan:
    """Le righe di oggi, in ordine, e ciò che è già fatto."""
    p = pending(c)
    engine_done = last_engine_day(c) == c.day.isoformat()
    tasks, done = [], []

    if t := problems(c, p.statements):
        tasks.append(t)

    # 1. Estratto conto
    if p.statements:
        cov = coverage(c.session, c.cfg, c.tenant)
        late = [
            a
            for a in c.cfg.bank_accounts
            if a.statement_required and (cov[a.key] is None or cov[a.key] < c.day)
        ]
        names = [f"{a.bank_name} …{a.iban[-4:]}" for a in late]
        tasks.append(Task("statement", "Carica l'estratto conto di oggi",
                          f"Mancano: {words(names)}. Il sistema abbina da solo i pagamenti "
                          "alle fatture; quando non è sicuro, chiede a te.",
                          body=lambda: statement_form(c)))  # fmt: skip
    elif c.cfg.bank_accounts:
        done.append("Estratti conto aggiornati")
    moves = today_movements(c)
    if matched := sum(res.outcome == "matched" for _, res in moves):
        done.append(f"{matched} {'pagamento abbinato' if matched == 1 else 'pagamenti abbinati'}"
                    " da soli")  # fmt: skip

    # 2. Incassi incerti
    if p.reconciliation:
        queue = pipeline.reconciliation_queue(c.session, c.tenant, until=c.day)
        first = queue[0] if queue else None
        if p.reconciliation == 1 and first is not None:
            who = first.customer.legal_name if first.customer else (first.tx.payer_name or "?")
            why = first.result.reason or "il sistema non sa a quale fattura va"
            title, text = ("Conferma un incasso",
                           f"{who} ha pagato {eur(first.tx.amount)}: {why}.")  # fmt: skip
        else:
            title, text = (
                f"Verifica {p.reconciliation} incassi incerti",
                "Il sistema propone un abbinamento o chiede a te: non indovina.",
            )
        held = queued_payments(c.session, c.tenant, c.day)
        names = sorted({cust.legal_name for _, cust in held if cust})
        if names:
            text += f" Finché non decidi, niente solleciti a {words(names)}."
        tasks.append(Task("reconciliation", title, text, page="riconciliazione",
                          label="Controlla"))  # fmt: skip

    # 3. Solleciti del giorno
    if not engine_done:
        tasks.append(Task(
            "prepare", "Prepara i solleciti di oggi",
            "Dopo l'estratto conto: senza i dati della banca di oggi non si sollecita."
            if p.statements else
            "Il sistema guarda chi è in ritardo e prepara il passo giusto: promemoria, "
            "sollecito, telefonata. Non parte niente senza di te.",
            state="wait" if p.statements else "todo", label="Prepara",
            run=lambda: prepare(c), ok=lambda msg: msg))  # fmt: skip
    else:
        done.append("Solleciti di oggi preparati")
    if missing := missing_texts(c):
        tasks.append(Task("texts", "Scrivi i testi mancanti",
                          f"{missing} {'azione' if missing == 1 else 'azioni'} senza il testo "
                          "dell'email: il programma li scrive dai modelli.",
                          label="Genera i testi", run=lambda: compose(c),
                          ok=lambda n: f"Testi generati: {n}"))  # fmt: skip

    # 4. Approvazioni
    if p.approvals:
        what = "un sollecito" if p.approvals == 1 else f"{p.approvals} solleciti"
        tasks.append(Task("approvals", f"Approva {what}", approvals_text(c),
                          page="approvazioni", label="Apri"))  # fmt: skip

    # 5. Invio
    ready = ready_emails(c)
    if ready:
        problem = real_sending_problem(c.cfg)
        where = ("nella casella di prova (Mailpit), nessuna email vera" if problem
                 else "ai clienti: sono email vere")  # fmt: skip
        tasks.append(Task(
            "send", "Invia le email",
            f"{many(ready, 'email pronta', 'email pronte').capitalize()}, vanno {where}. "
            "Prima di inviare il sistema ricontrolla che nessuno abbia pagato.",
            label="Invia",
            run=lambda: send(c), ok=sent_message, body=lambda: send_checks(c, ready)))  # fmt: skip
    if sent := sent_today(c):
        done.append(f"{sent} {'email inviata' if sent == 1 else 'email inviate'}")

    # 6. Risposte
    if p.replies:
        tasks.append(Task(
            "replies", "Gestisci una risposta" if p.replies == 1
            else f"Gestisci {p.replies} risposte",
            replies_text(c), page="risposte", label="Leggi"))  # fmt: skip

    # Quando vuoi
    tasks.append(Task("receive", "Ricevi le risposte dei clienti",
                      "Le risposte arrivate vengono lette e classificate con l'AI. "
                      "Le decisioni importanti restano a te.", state="any", label="Ricevi",
                      run=lambda: receive(c), ok=received_message))  # fmt: skip
    ibans = c.session.scalar(select(func.count(CustomerBankAccount.id)).where(
        CustomerBankAccount.tenant_id == c.tenant.id,
        CustomerBankAccount.status == BankAccountStatus.SUGGESTED)) or 0  # fmt: skip
    if ibans:
        tasks.append(Task("ibans", f"Conferma {many(ibans, 'IBAN nuovo', 'IBAN nuovi')}",
                          "Conti visti nei pagamenti dei clienti: confermati, aiutano a "
                          "riconoscere i prossimi incassi.", state="any",
                          page="riconciliazione", label="Guarda"))  # fmt: skip
    if p.anomalies:
        tasks.append(Task("anomalies",
                          f"{many(p.anomalies, 'anomalia', 'anomalie').capitalize()} nei file "
                          "importati", "Dati strani nelle fatture o nell'anagrafica: da "
                          "correggere nel gestionale.", state="any", page="anomalie",
                          label="Guarda"))  # fmt: skip
    return Plan(tasks, done)


def approvals_text(c) -> str:
    from dashboard.views.approvazioni import level_name
    from dashboard.views.approvazioni import pending as to_approve

    actions = to_approve(c)
    names = {cu.id: cu.legal_name for cu in c.session.scalars(
        select(Customer).where(Customer.id.in_({a.customer_id for a in actions})))}  # fmt: skip
    parts = [f"{level_name(a.level).lower()} a {names.get(a.customer_id, '?')}"
             for a in actions[:3]]  # fmt: skip
    more = len(actions) - len(parts)
    text = words(parts) + (f" e altre {more}" if more else "")
    text = text[0].upper() + text[1:]
    end = "" if text.endswith(".") else "."
    return f"{text}{end} Leggi l'email, correggila se serve, approva."


def replies_text(c) -> str:
    rows = c.session.execute(
        select(Message, Customer.legal_name)
        .outerjoin(Customer, Customer.id == Message.customer_id)
        .where(Message.tenant_id == c.tenant.id, Message.direction == MessageDirection.INBOUND,
               Message.status == MessageStatus.TO_REVIEW)
        .order_by(Message.id).limit(3)
    ).all()  # fmt: skip
    parts = []
    for msg, name in rows:
        what = CATEGORY_LABELS.get(msg.classification or "", "da leggere")
        parts.append(f"{name or 'mittente sconosciuto'}: {what}")
    return "; ".join(parts) + ". Il sistema ha già fatto quello che poteva: il resto è tuo."


# --- azioni ---------------------------------------------------------------------------------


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


def compose(c) -> int:
    done, errors = pipeline.compose_messages(c.session, c.cfg, c.tenant)
    if errors:
        raise ValueError("; ".join(errors))
    return sum(done.values())


def send(c):
    confirmed = st.session_state.get("volume-ok", False)
    r = pipeline.send_messages(c.session, c.cfg, c.tenant, c.day, sender_from_env(),
                               confirmed_by=c.user if confirmed else None)  # fmt: skip
    if r.error:
        raise ValueError(f"invio interrotto: {r.error}")
    return r


def sent_message(r) -> str:
    return (f"Inviate {sum(r.sent.values())} email"
            + (f"; superate {sum(r.superseded.values())}" if r.superseded else "")
            + (f"; tornate in approvazione {r.returned}" if r.returned else "")
            + (f"; oggi non si invia: {r.not_allowed}" if r.not_allowed else ""))  # fmt: skip


def receive(c):
    try:
        pipeline.delivery_outcomes(c.session, c.cfg, c.tenant, c.day)
        return pipeline.receive_replies(c.session, c.day, sender_from_env())
    except OSError as exc:
        raise ValueError(f"Mailpit non raggiungibile: {exc}") from exc


def received_message(r) -> str:
    kinds = sorted({CATEGORY_LABELS.get(x.category or "", x.category or "non classificata")
                    for x in r[1]})  # fmt: skip
    return f"Nuove risposte: {r[0] or 'nessuna'}; classificate {len(r[1])}" + (
        f": {', '.join(kinds)}" if kinds else ""
    )


# --- controlli sotto le righe -----------------------------------------------------------------


def problems_body(c, stale: int) -> None:
    status = bank_data_status(c.session, c.cfg, c.tenant, c.day)
    if status.problem and not stale:
        st.error(f"Oggi non si sollecita e non si invia nulla: {status.problem}.")
    for block in open_blocks(c.session, c.tenant):
        with st.form(f"sblocco-{block.id}"):
            st.error(f"Estratto di {block.payload['conto']} non coerente: {block.reason}.")
            why = st.selectbox("Motivo dello sblocco", list(RELEASE_REASONS),
                               format_func=RELEASE_REASONS.get,
                               key=f"motivo-{block.id}")  # fmt: skip
            note = st.text_input("Nota (obbligatoria)", key=f"nota-{block.id}")
            if st.form_submit_button("Sblocca", disabled=not c.can_act):
                act(c, lambda b=block, w=why, n=note: release_block(
                        c.session, c.tenant, b.id, c.user, w, n, c.day),
                    lambda _: "Estratto sbloccato: il motivo resta nel registro")  # fmt: skip
    riba = riba_awaiting_outcome(c.session, c.cfg, c.tenant, c.day)
    if riba:
        docs = ", ".join(sorted({f"{x.number} ({x.due_date:%d/%m})" for x in riba}))
        st.warning(f"{len(riba)} Ri.Ba. scadute da più di {c.cfg.dunning.riba_outcome_days} "
                   f"giorni senza esito della banca: non si sollecitano finché la banca non "
                   f"comunica l'insoluto. Verificare con la banca: {docs}.")  # fmt: skip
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


def statement_form(c) -> None:
    accounts = {a.key: f"{a.bank_name} (…{a.iban[-4:]})" for a in c.cfg.bank_accounts}
    with st.form("estratto", clear_on_submit=True):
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


def send_checks(c, ready: int) -> None:
    """Il limite di sicurezza sul numero di email: oltre, serve una conferma esplicita."""
    volume = Outbox(c.session, c.cfg, c.tenant, None).volume_problem(c.day, ready)
    if volume:
        st.warning(f"Limite di sicurezza: {volume}.")
        st.checkbox(f"Ho controllato: confermo l'invio di {ready} messaggi", key="volume-ok")


def movements_box(c) -> None:
    """Conti, movimenti di oggi e un altro estratto: tutto in una scheda chiusa."""
    cov = coverage(c.session, c.cfg, c.tenant)
    rows = []
    for a in c.cfg.bank_accounts:
        until = cov.get(a.key)
        state = "da caricare" if until is None or until < c.day else "aggiornato ✓"
        rows.append([f"{a.bank_name} · …{a.iban[-4:]}",
                     f"{until:%d/%m/%Y}" if until else "mai", state])  # fmt: skip
    with st.expander("Estratti conto e movimenti di oggi"):
        st.html(ui.table_html(["Conto", "Aggiornato al", ""], rows, right=2))
        moves = today_movements(c)
        if moves:
            counts = {}
            for _, res in moves:
                counts[res.outcome] = counts.get(res.outcome, 0) + 1
            chips = [(str(len(moves)), "movimenti di oggi", "")]
            chips += [(str(counts[o]), label, tone) for o, label, tone in CHIPS if counts.get(o)]
            st.html(ui.chips_html(chips))
            st.dataframe([{"Ordinante": tx.payer_name or "-", "Importo": eur(tx.amount),
                           "Esito": OUTCOMES.get(res.outcome, res.outcome),
                           "Come": RULES.get(res.rule, res.rule.replace("_", " "))}
                          for tx, res in moves], hide_index=True, width="stretch")  # fmt: skip
        if all(r[2] != "da caricare" for r in rows):
            st.html(ui.section_html("Carica un altro estratto."))
            statement_form(c)


def pause_box(c) -> None:
    if pause_reason(c.session, c.tenant):
        return
    with st.popover("Sospendi tutti gli invii"):
        why = st.text_input("Motivo", key="motivo-sospensione")
        if st.button("Sospendi gli invii", disabled=not c.can_act or not why.strip()):
            act(c, lambda: pause_sending(c.session, c.tenant, c.user, why.strip(), c.day),
                lambda _: "Invii sospesi: non parte nulla fino alla ripresa")  # fmt: skip


# --- pagina ---------------------------------------------------------------------------------


def go_link(task: Task, primary: bool) -> None:
    page = st.session_state.get("_pages", {}).get(task.page)
    if page is not None:
        with st.container(key=f"{'gofirst' if primary else 'go'}-{task.key}"):
            st.page_link(page, label=f"{task.label} →")


def show(c, task: Task, n: int | None, first: bool) -> None:
    state = "first" if first else task.state
    with st.container(key=f"card-task-{task.key}-{state}"):
        num, body, button = st.columns([0.6, 7, 1.6], vertical_alignment="center", gap="medium")
        if n is not None:
            num.html(f'<div class="sl-tnum">{n}</div>')
        body.html(f'<div class="sl-task"><h3>{escape(task.title)}</h3>'
                  f"<p>{escape(task.text)}</p></div>")  # fmt: skip
        with button:
            if task.page:
                go_link(task, first)
            elif task.run is not None:
                off = not c.can_act or task.state == "wait"
                if st.button(
                    task.label,
                    key=f"do-{task.key}",
                    disabled=off,
                    type="primary" if first else "secondary",
                    width="stretch",
                ):
                    act(c, task.run, task.ok)
        if task.body is not None and task.state != "wait":
            task.body()


def situation(c) -> None:
    o = overview(c.session, c.cfg, c.tenant.id, c.day)
    customers = c.session.scalar(select(func.count(Customer.id)).where(
        Customer.tenant_id == c.tenant.id))  # fmt: skip
    old = old_share(o)
    overdue, unit = ui.money(o.overdue)
    ui.section("La situazione.", "Aggiornata a oggi.")
    ui.kpis([
        ui.Kpi("Scaduto da incassare", overdue, unit,
               f"il {ui.num(old * 100)}% da più di 60 giorni" if old else "rate scadute"),
        ui.Kpi("Clienti in ritardo", str(o.customers_overdue), note=f"su {customers} clienti"),
        ui.Kpi("Tempo medio d'incasso", ui.num(o.days_to_pay) if o.days_to_pay is not None
               else "-", "giorni", "dalla fattura al pagamento"),
    ])  # fmt: skip
    rows = [(bucket_name(k), v) for k, v in o.buckets.items() if k != UNDATED and v > 0]
    if rows:
        st.html(ui.stack_html("Scaduto per anzianità", ui.short_eur(o.overdue), rows))
    page = st.session_state.get("_pages", {}).get("andamento")
    if page is not None:
        with st.container(key="go-andamento"):
            st.page_link(page, label="Vedi l'andamento →")


def headline(count: int) -> str:
    if not count:
        return "Per ora non c'è niente da fare."
    if count == 1:
        return "Oggi c'è una cosa da fare."
    return f"Oggi ci sono {many(count, 'cosa', 'cose')} da fare, in quest'ordine."


def render() -> None:
    c = ctx()
    p = plan(c)
    hello = ui.greeting() if c.day == date.today() else "Buongiorno."
    with st.container(key="column"):
        ui.header(ui.long_date(c.day).capitalize(), hello, headline(p.count))
        ui.need_name(c)
        todo = p.todo
        first = next((t for t in todo if t.state == "todo"), None)
        for n, task in enumerate(todo, start=1):
            show(c, task, n, task is first)
        if p.done:
            st.html(
                '<div class="sl-done">'
                + "".join(f"<span>{escape(d)}</span>" for d in p.done)
                + "</div>"
            )
        later = [t for t in p.tasks if t.state == "any"]
        ui.section("Quando vuoi.", "Niente di urgente.")
        for task in later:
            show(c, task, None, False)
        with st.container(key="tools"):
            movements_box(c)
            pause_box(c)
        situation(c)


def count_todo(c) -> int:
    """Per il numero accanto a «Oggi» nel menu."""
    return plan(c).count
