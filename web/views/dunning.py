"""Solleciti: schede della pagina, filtri dello storico, scheda di un sollecito, invio.

I dati vengono da `app.reporting.dunning`; le decisioni (approva, scarta, modifica, invia)
dalle funzioni che usano già i comandi: `approve`/`discard` del motore, `edit_message`,
`pipeline.send_messages`. Qui solo la loro forma per la pagina e i testi per le persone.
"""

from dataclasses import dataclass, replace
from datetime import date
from urllib.parse import urlencode

from app import pipeline
from app.dunning.engine import approve
from app.messaging.compose import Composer, task_sheet
from app.messaging.edit import VARIABLES, prepare_edit, text_html
from app.models import DunningAction, Message
from app.models.enums import ActionKind, ActionStatus, MessageChannel, MessageStatus
from app.reporting.dunning import GROUPS, ActionRow, action_rows, group_counts, rows_for
from app.sending.dispatcher import (
    DispatchResult,
    pause_reason,
    send_day_problem,
    unverified_sends,
)
from app.sending.transport import html_document, sender_from_env
from web.context import Ctx
from web.formats import plural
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
    tab = params.get("scheda") if params.get("scheda") in GROUPS else None
    counts = group_counts(c.db, c.tenant.id, c.day)
    if tab is None:  # si apre dove c'è da lavorare
        tab = next((g for g in ("approvare", "pronti", "attivita") if counts[g]), "inviati")
    rows = action_rows(c.db, c.cfg, c.tenant.id, c.day, tab)
    data = {"tab": tab, "tabs": GROUPS, "counts": counts, "rows": rows,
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
    return ActionView(row, action, msg, editable, sheet, values, VARIABLES,
                      f"{mc.from_name} <{mc.from_address}>", lang, lines, preview)  # fmt: skip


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


def send(c: Ctx, only: set[int] | None = None, confirmed: bool = False) -> DispatchResult:
    return pipeline.send_messages(c.db, c.cfg, c.tenant, c.day, sender_from_env(),
                                  confirmed_by=c.login.user.email if confirmed else None,
                                  only=only)  # fmt: skip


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
