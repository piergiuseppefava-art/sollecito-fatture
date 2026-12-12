"""Solleciti: schede della pagina, filtri dello storico, scheda di un sollecito, invio.

I dati vengono da `app.reporting.dunning`; le decisioni (approva, scarta, modifica, invia)
dalle funzioni che usano già i comandi: `approve`/`discard` del motore, `edit_message`,
`pipeline.send_messages`. Qui solo la loro forma per la pagina e i testi per le persone.
"""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import urlencode

from sqlalchemy import select

from app import pipeline
from app.dunning import personalized
from app.dunning.engine import DunningError, approve
from app.locks import tenant_lock
from app.messaging.compose import ComposeError, Composer, task_sheet
from app.messaging.edit import VARIABLES, Draft, EditError, prepare_edit, text_html
from app.models import Customer, DunningAction, Invoice, Message
from app.models.enums import ActionKind, ActionStatus, MessageChannel, MessageStatus
from app.receivables.aging import installment_lines
from app.reporting.dunning import (
    GROUPS,
    ActionRow,
    action_rows,
    group_counts,
    label_for,
    rows_for,
)
from app.reporting.invoice_detail import _names, person
from app.sending.dispatcher import (
    DispatchResult,
    pause_reason,
    send_day_problem,
    unverified_sends,
)
from app.sending.transport import html_document, sender_from_env
from web.context import Ctx
from web.formats import plural
from web.views import replies as replies_view
from web.views.invoices import Page, paginate

OUTCOMES = {
    "pagato": ("Pagato dopo il sollecito", "Pagato in parte"),
    "risposta": ("Risposta:",),
    "problema": ("Non consegnato", "Invio fallito", "Invio da verificare"),
    "inviato": ("Inviato", "Consegnato"),
}
OUTCOME_LABELS = {"pagato": "Pagati dopo", "risposta": "Con risposta",
                  "problema": "Non consegnati", "inviato": "Senza esito"}  # fmt: skip


def _date(raw):
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


@dataclass
class HistoryFilters:
    """Filtri dello storico degli inviati (nell'indirizzo, come per le fatture)."""

    q: str = ""
    level: str = ""
    channel: str = ""
    outcome: str = ""
    start: date | None = None
    end: date | None = None
    page: int = 1
    per_page: int = 25

    @classmethod
    def parse(cls, params) -> "HistoryFilters":
        f = cls(q=(params.get("q") or "").strip()[:100], level=params.get("livello") or "",
                channel=params.get("canale") or "",
                outcome=params.get("esito") if params.get("esito") in OUTCOMES else "",
                start=_date(params.get("dal")), end=_date(params.get("al")))  # fmt: skip
        try:
            f.page = max(1, int(params.get("pagina") or 1))
        except ValueError:
            f.page = 1
        return f

    def url(self, **change) -> str:
        f = replace(self, **change)
        out = [("scheda", "inviati")]
        for key, value in (("q", f.q), ("livello", f.level), ("canale", f.channel),
                           ("esito", f.outcome)):  # fmt: skip
            if value:
                out.append((key, value))
        if f.start:
            out.append(("dal", f.start.isoformat()))
        if f.end:
            out.append(("al", f.end.isoformat()))
        if f.page > 1:
            out.append(("pagina", str(f.page)))
        return "/solleciti?" + urlencode(out)

    @property
    def active(self) -> bool:
        return bool(self.q or self.level or self.channel or self.outcome or self.start or self.end)

    def apply(self, rows: list[ActionRow]) -> list[ActionRow]:
        out = rows
        if self.q:
            q = self.q.casefold()
            out = [r for r in out if q in r.customer_name.casefold()
                   or any(q in n.casefold() for _, n in r.invoices)]  # fmt: skip
        if self.level:
            out = [r for r in out if r.level == self.level]
        if self.channel:
            out = [r for r in out if r.channel == self.channel]
        if self.outcome:
            out = [r for r in out if r.outcome.startswith(OUTCOMES[self.outcome])]
        if self.start:
            out = [r for r in out if r.sent_on and r.sent_on >= self.start]
        if self.end:
            out = [r for r in out if r.sent_on and r.sent_on <= self.end]
        return out


def page_context(c: Ctx, params) -> dict:
    tabs = GROUPS | {"risposte": "Risposte"}
    tab = params.get("scheda") if params.get("scheda") in tabs else None
    counts = group_counts(c.db, c.tenant.id, c.day)
    replies = replies_view.queue(c)
    counts["risposte"] = len(replies)
    if tab is None:  # si apre dove c'è da lavorare
        tab = next((g for g in ("approvare", "risposte", "pronti", "attivita") if counts[g]),
                   "inviati")  # fmt: skip
    if tab == "risposte":
        return {"tab": tab, "tabs": tabs, "counts": counts, "rows": [], "replies": replies,
                "customers": replies_view.customers(c) if any(r.customer is None
                                                              for r in replies) else [],
                "roles": replies_view.ROLES, "banners": banners(c, counts)}  # fmt: skip
    rows = action_rows(c.db, c.cfg, c.tenant.id, c.day, tab)
    data = {"tab": tab, "tabs": tabs, "counts": counts, "rows": rows,
            "banners": banners(c, counts)}  # fmt: skip
    if tab == "inviati":
        f = HistoryFilters.parse(params)
        chosen = f.apply(rows)
        data |= {
            "hf": f, "page": paginate(chosen, f), "outcome_labels": OUTCOME_LABELS,
            "levels": sorted({r.level for r in rows}),
            "channels": sorted({r.channel for r in rows}),
        }  # fmt: skip
    else:
        data["page"] = Page(rows, len(rows), 1, 1, 1 if rows else 0, len(rows), [1])
    if tab == "pronti":
        data["emails_ready"] = sum(1 for r in rows if not r.is_pec and r.message is not None
                                   and r.message.status == MessageStatus.DRAFT)  # fmt: skip
    return data


def banners(c: Ctx, counts: dict) -> list[tuple[str, str, str]]:
    """Avvisi sopra le schede: (tono, titolo, testo)."""
    out = []
    paused = pause_reason(c.db, c.tenant)
    if paused:
        out.append(("crit", "Invii sospesi", paused))
    elif counts["pronti"]:
        problem = send_day_problem(c.cfg, c.day)
        if problem:
            out.append(("warn", "Oggi non si invia",
                        f"{problem.capitalize()}: i solleciti approvati partono al prossimo "
                        "giorno d'invio."))  # fmt: skip
    stuck = unverified_sends(c.db, c.tenant)
    if stuck:
        out.append(("warn", plural(len(stuck), "invio da verificare", "invii da verificare"),
                    "Il processo si è interrotto durante la consegna: controlla in Mailpit o nel "
                    "servizio d'invio se sono partiti (comando verifica-invio)."))  # fmt: skip
    return out


# --- un sollecito --------------------------------------------------------------------------


@dataclass
class ActionView:
    row: ActionRow
    action: DunningAction
    message: Message | None
    editable: bool  # testo modificabile: bozza di un'azione da approvare
    sheet: str | None  # scheda dell'attività (telefonata, recupero legale)
    values: dict[str, str]  # valori delle variabili, dal codice
    variables: dict[str, str]
    from_line: str
    lang: str
    lines: list  # rate citate, con importi e date calcolati dal codice (Composer.rows)
    preview: str | None  # documento HTML dell'email, lo stesso che parte
    decided_by: str = ""  # nome di chi ha deciso (o «Sistema»)

    @property
    def is_task(self) -> bool:
        return self.action.kind == ActionKind.TASK


def find(c: Ctx, action_id: int) -> DunningAction | None:
    action = c.db.get(DunningAction, action_id)
    if action is None or action.tenant_id != c.tenant.id or action.planned_on > c.day:
        return None
    return action


def action_view(c: Ctx, action: DunningAction) -> ActionView:
    row = rows_for(c.db, c.cfg, c.tenant.id, c.day, [action])[0]
    msg = row.message
    editable = (action.status == ActionStatus.PENDING_APPROVAL and msg is not None
                and msg.status == MessageStatus.DRAFT)  # fmt: skip
    sheet = task_sheet(c.db, c.cfg, c.tenant, action) if action.kind == ActionKind.TASK else None
    values: dict[str, str] = {}
    lang = "it"
    preview = None
    if msg is not None:
        lang = (msg.generation or {}).get("lingua", "it")
        draft = prepare_edit(c.db, c.cfg, c.tenant, action, msg.subject or "", msg.body_text or "")
        values = draft.values
        preview = email_document(msg.body_html or text_html(msg.body_text or ""),
                                 msg.subject or "", lang)  # fmt: skip
    mc = c.cfg.messaging
    lines = Composer(c.db, c.cfg, c.tenant).rows(action)
    who = person(action.decided_by, _names(c.db, c.tenant.id))
    return ActionView(row, action, msg, editable, sheet, values, VARIABLES,
                      f"{mc.from_name} <{mc.from_address}>", lang, lines, preview, who)  # fmt: skip


def email_document(body_html: str, subject: str, lang: str) -> str:
    """Il documento HTML che parte con l'email (stessa funzione dell'invio)."""
    return html_document(body_html, subject, lang)


def compose(c: Ctx, action: DunningAction) -> Message:
    """Testo di un'azione rimasta senza (errore al momento della preparazione)."""
    return Composer(c.db, c.cfg, c.tenant).compose(action)


def preview(c: Ctx, action: DunningAction, subject: str, body: str):
    return prepare_edit(c.db, c.cfg, c.tenant, action, subject, body)


def approve_action(c: Ctx, action: DunningAction) -> str:
    approve(c.db, c.tenant, action, c.login.user.email, c.day)
    if action.kind == ActionKind.TASK:
        return "Attività approvata: ora è tra le attività da fare"
    if action.channel == MessageChannel.PEC:
        return "Approvato: scarica la lettera e inviala con la PEC"
    return "Approvato: partirà con il prossimo invio"


DAY_RUNNING = "giornata in corso, riprova tra poco"


def send(c: Ctx, only: set[int] | None = None, confirmed: bool = False) -> DispatchResult:
    """Con il blocco della giornata (`app.locks`): mai insieme al comando della giornata.
    Il commit si fa prima di liberarlo."""
    with tenant_lock(c.db.get_bind(), c.tenant.id) as free:
        if not free:
            return DispatchResult(c.day, not_allowed=DAY_RUNNING)
        result = pipeline.send_messages(c.db, c.cfg, c.tenant, c.day, sender_from_env(),
                                        confirmed_by=c.login.user.email if confirmed else None,
                                        only=only)  # fmt: skip
        c.db.commit()
        return result


def sent_text(r: DispatchResult) -> tuple[str, str]:
    """Messaggio per la persona e tono (ok · err)."""
    n = sum(r.sent.values())
    parts = []
    if n:
        parts.append(plural(n, "sollecito inviato", "solleciti inviati"))
    if r.not_allowed and not n:
        parts.append(f"Nessun invio: {r.not_allowed}")
    superseded = sum(r.superseded.values())
    if superseded:
        reasons = "; ".join(r.superseded)
        parts.append(f"{plural(superseded, 'superato', 'superati')} prima dell'invio ({reasons})")
    for reason, count in r.skipped.items():
        parts.append(f"{count} {reason}")
    if r.returned:
        parts.append(plural(r.returned, "tornato in approvazione", "tornati in approvazione"))
    if r.error:
        parts.append(f"invio interrotto: {r.error}")
    if not parts:
        parts.append("Nessun sollecito da inviare")
    return "; ".join(parts), "ok" if n and not r.error else "err"


# --- sollecito personalizzato ---------------------------------------------------------------


@dataclass
class NewChoice:
    customer_id: int | None
    installment_ids: set[int]
    level: str
    channel: str
    subject: str | None  # testo scritto a mano (None: quello del modello)
    body: str | None

    @classmethod
    def parse(cls, data) -> "NewChoice":
        def number(raw):
            return int(raw) if raw and str(raw).isdigit() else None

        ids = {int(x) for x in data.getlist("rata") if x.isdigit()}
        fresh = data.get("rigenera") == "1" or "testo" not in data
        return cls(number(data.get("cliente")), ids, data.get("livello") or "",
                   data.get("canale") or "", None if fresh else data.get("oggetto") or "",
                   None if fresh else data.get("testo") or "")  # fmt: skip


def overdue_customers(c: Ctx) -> list[tuple[int, str, Decimal]]:
    """Clienti con rate scadute non pagate: (id, nome, scaduto), per nome."""
    totals: dict[int, Decimal] = defaultdict(Decimal)
    for x in installment_lines(c.db, c.cfg, c.tenant.id, c.day, open_only=True):
        if x.days_overdue and x.days_overdue > 0 and x.residual > 0:
            totals[x.customer_id] += x.residual
    if not totals:
        return []
    names = {cid: name for cid, name in c.db.execute(select(Customer.id, Customer.legal_name)
             .where(Customer.tenant_id == c.tenant.id, Customer.id.in_(list(totals))))}  # fmt: skip
    return sorted(((cid, names[cid], amount) for cid, amount in totals.items()),
                  key=lambda t: t[1].casefold())  # fmt: skip


def new_context(c: Ctx, params) -> dict:
    """Pagina del sollecito personalizzato: dal cliente o dalla fattura (pulsante Sollecita)."""
    customer_id = int(params["cliente"]) if (params.get("cliente") or "").isdigit() else None
    invoice_id = int(params["fattura"]) if (params.get("fattura") or "").isdigit() else None
    if customer_id is None and invoice_id is not None:
        inv = c.db.get(Invoice, invoice_id)
        if inv is not None and inv.tenant_id == c.tenant.id:
            customer_id = inv.customer_id
    data: dict = {"customers": overdue_customers(c), "customer_id": customer_id, "opts": None}
    if customer_id is not None:
        try:
            opts = personalized.options(c.db, c.cfg, c.tenant, customer_id, c.day)
        except DunningError:
            return data | {"customer_id": None}
        only_invoice = invoice_id if any(x.invoice_id == invoice_id for x in opts.lines) else None
        data |= {"opts": opts, "only_invoice": only_invoice}
    return data


@dataclass
class NewPreview:
    error: str | None = None
    is_task: bool = False
    level: str = ""
    sheet: str | None = None
    view: object = None  # per partials/email_preview.html: message, from_line, preview
    draft: Draft | None = None
    subject: str = ""
    body: str = ""
    values: dict = field(default_factory=dict)
    channel: str = ""
    recipients: list = field(default_factory=list)
    total: Decimal = Decimal("0.00")


def new_preview(c: Ctx, choice: NewChoice) -> NewPreview:
    """Il sollecito com'è se lo si crea ora: creato e composto dentro una transazione che si
    annulla subito, con le stesse funzioni della creazione vera. Niente resta salvato."""
    if choice.customer_id is None:
        return NewPreview(error="scegli il cliente")
    point = c.db.begin_nested()
    try:
        action = personalized.create(c.db, c.cfg, c.tenant, choice.customer_id,
                                     choice.installment_ids, choice.level, choice.channel,
                                     c.login.user.email, c.day, approve_now=False)  # fmt: skip
        out = NewPreview(level=label_for(c.cfg, action), total=action.total)
        if action.kind == ActionKind.TASK:
            out.is_task = True
            out.sheet = task_sheet(c.db, c.cfg, c.tenant, action)
            return out
        msg = c.db.get(Message, action.message_id)
        lang = (msg.generation or {}).get("lingua", "it")
        subject = msg.subject if choice.subject is None else choice.subject
        body = msg.body_text if choice.body is None else choice.body
        draft = prepare_edit(c.db, c.cfg, c.tenant, action, subject, body)
        mc = c.cfg.messaging
        out.draft = draft if choice.body is not None else None
        out.subject, out.body, out.values = subject, body, draft.values
        out.channel, out.recipients = action.channel, list(msg.to_addresses or [])
        out.view = SimpleNamespace(
            message=SimpleNamespace(to_addresses=list(msg.to_addresses or []),
                                    cc_addresses=list(msg.cc_addresses or []),
                                    subject=draft.subject, attachments=list(msg.attachments or [])),
            from_line=f"{mc.from_name} <{mc.from_address}>",
            preview=email_document(draft.body_html or text_html(draft.body_text),
                                   draft.subject, lang),
        )  # fmt: skip
        return out
    except (DunningError, EditError, ComposeError) as exc:
        return NewPreview(error=str(exc))
    finally:
        point.rollback()


def create_new(c: Ctx, choice: NewChoice) -> DunningAction:
    if choice.customer_id is None:
        raise DunningError("scegli il cliente")
    return personalized.create(c.db, c.cfg, c.tenant, choice.customer_id, choice.installment_ids,
                               choice.level, choice.channel, c.login.user.email, c.day,
                               subject=choice.subject, body=choice.body)  # fmt: skip
