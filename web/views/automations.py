"""Automazioni: come lavora il sistema per questa azienda, letto dal file di configurazione.

Tutto in sola lettura (si cambia nel file `config/tenants/<slug>.yaml` e si controlla con
`app.config valida`); l'unica azione è l'interruttore degli invii, per gli amministratori,
con le stesse funzioni di `sospendi-invii` e `riprendi-invii`.
"""

import os
import re
from dataclasses import dataclass
from datetime import date, timedelta

from markupsafe import Markup, escape

from app.config import ConfigError
from app.messaging.templates import CLASSES, load_language
from app.reconciliation.bank_data import coverage, required_until
from app.reporting.invoices import level_name
from app.reporting.pending import last_engine_day
from app.sending.dispatcher import PAUSE_ENV, pause_reason, send_day_problem, sending_paused
from web.context import Ctx
from web.formats import MONTHS, WEEKDAYS
from web.views.schedule import METHODS

CHANNELS = {"email": "Email", "pec": "PEC (lettera da inviare a mano)"}
TASKS = {"telefonata": "Telefonata", "recupero_legale": "Pratica al legale"}
CLASS_WORDS = {"buon_pagatore": "Buon pagatore", "ritardi_occasionali": "Ritardi occasionali",
               "ritardi_frequenti": "Ritardi frequenti"}  # fmt: skip
PARTIAL = {"repeat_level": "ripete lo stesso livello una volta, poi prosegue",
           "next_level": "passa al livello successivo"}  # fmt: skip
APPROVAL = {"per_level": "lo decide ogni livello (qui sotto)",
            "all": "una persona approva tutto ciò che arriva al cliente"}  # fmt: skip
# segnaposti dei modelli: li riempie sempre il codice
PLACEHOLDERS = {
    "greeting": "saluto iniziale", "opening": "frase d'apertura (scelta dallo storico)",
    "table": "tabella delle fatture con importi, scadenze e ritardo",
    "payment": "dati per il bonifico", "closing": "frase di chiusura",
    "signature": "firma dell'azienda", "customer": "nome del cliente",
    "company": "nome dell'azienda", "notes": "note sulle fatture (contestazioni, rate)",
    "total": "totale dovuto", "reference": "causale del bonifico", "iban": "IBAN del conto",
    "bank": "banca del conto", "beneficiary": "intestatario del conto",
    "promised_date": "data promessa dal cliente", "promise_amount": "importo promesso",
    "phone": "telefono dell'azienda", "from_name": "chi firma",
    "invoice_list": "elenco delle fatture",
}  # fmt: skip
PLACEHOLDER_RE = re.compile(r"\$(\w+)|\$\{(\w+)\}")
HORIZON_DAYS = 60


@dataclass
class Step:
    key: str
    title: str
    kind: str  # message / task
    when: str  # «10 giorni dopo la scadenza»
    total_days: int | None  # giorni dalla scadenza, circa
    channel: str
    template: str | None
    approval: bool
    assign_to: str | None


def _days(n: int) -> str:
    return "1 giorno" if n == 1 else f"{n} giorni"


def ladder(c: Ctx) -> list[Step]:
    steps, total = [], 0
    roles = c.cfg.routing.roles
    for lv in c.cfg.dunning.escalation:
        if lv.days_from_due is not None:
            total = lv.days_from_due
            when = f"{_days(lv.days_from_due)} dopo la scadenza"
        else:
            total += lv.days_after_previous or 0
            when = f"{_days(lv.days_after_previous or 0)} dopo il passo precedente"
        role = roles.get(lv.assign_to) if lv.assign_to else None
        steps.append(Step(
            key=lv.level, title=level_name(lv.level), kind=lv.kind, when=when, total_days=total,
            channel=CHANNELS.get(lv.channel or "", "Attività per una persona"),
            template=lv.template,
            approval=lv.requires_approval or c.cfg.dunning.approval_mode == "all",
            assign_to=(role.name or role.key) if role else lv.assign_to))  # fmt: skip
    return steps


def next_send_day(c: Ctx) -> date | None:
    for i in range(HORIZON_DAYS):
        d = c.day + timedelta(days=i)
        if send_day_problem(c.cfg, d) is None:
            return d
    return None


def quiet_periods(c: Ctx) -> list[str]:
    out = []
    for m1, d1, m2, d2 in c.cfg.dunning.quiet_periods:
        out.append(f"dal {d1} {MONTHS[m1 - 1]} al {d2} {MONTHS[m2 - 1]}")
    return out


def status(c: Ctx) -> dict:
    last = last_engine_day(c.db, c.tenant)
    paused = sending_paused(c.db, c.tenant)
    required = required_until(c.cfg, c.day)
    cov = coverage(c.db, c.cfg, c.tenant)
    accounts = [(a, cov.get(a.key)) for a in c.cfg.bank_accounts if a.statement_required]
    return {
        "last_run": date.fromisoformat(last) if last else None,
        "pause": pause_reason(c.db, c.tenant),
        "pause_env": os.environ.get(PAUSE_ENV, "").strip() not in ("", "0"),
        "paused_by_company": paused is not None,
        "paused_by": paused.actor if paused else None,
        "paused_on": date.fromisoformat(paused.payload["data"]) if paused else None,
        "paused_reason": paused.reason if paused else None,
        "today_problem": send_day_problem(c.cfg, c.day),
        "next_send": next_send_day(c),
        "required": required,
        "stale": [a for a, d in accounts if d is None or d < required],
        "accounts": accounts,
    }


def page_context(c: Ctx) -> dict:
    d, r, rep = c.cfg.dunning, c.cfg.reconciliation, c.cfg.replies
    roles = c.cfg.routing.roles
    send_days = ", ".join(WEEKDAYS[i] for i in sorted(d.send_days))
    return {
        "s": status(c),
        "steps": ladder(c),
        "d": d, "r": r, "rep": rep, "m": c.cfg.messaging,
        "approval_mode": APPROVAL.get(d.approval_mode, d.approval_mode),
        "partial": PARTIAL.get(d.partial_payment, d.partial_payment),
        "send_days": send_days,
        "quiet": quiet_periods(c),
        "reminder_methods": ", ".join(METHODS.get(x, x) for x in d.reminder.methods) or "tutte",
        "excluded": sorted(d.excluded_customers.items()),
        "llm_reconciliation": r.llm.enabled,
        "disputes": ", ".join(rep.forward_disputes_to) or "solo il commerciale del cliente",
        "extensions": ("le ricevono " + ", ".join(rep.forward_extensions_to))
        if rep.forward_extensions_to else "restano nella coda delle risposte",
        "roles": [(k, v.name, v.email) for k, v in roles.items()],
        "config_file": f"config/tenants/{c.tenant.slug}.yaml", "slug": c.tenant.slug,
        "can_switch": c.login.user.role == "admin",
    }  # fmt: skip


# --- modelli dei testi -------------------------------------------------------------------------


def highlight(text: str) -> Markup:
    """Testo del modello con i segnaposti evidenziati (e spiegati al passaggio)."""
    out, last = [], 0
    for m in PLACEHOLDER_RE.finditer(text):
        name = m.group(1) or m.group(2)
        out.append(escape(text[last : m.start()]))
        tip = PLACEHOLDERS.get(name, "dato inserito dal codice")
        out.append(Markup('<mark class="ph" title="{}">{}</mark>').format(tip, m.group(0)))
        last = m.end()
    out.append(escape(text[last:]))
    return Markup("").join(out)


def template_context(c: Ctx, name: str, code: str) -> dict | None:
    """Un modello in una lingua; None se il modello non c'è."""
    others = {c.cfg.messaging.foreign_language, *c.cfg.messaging.languages_by_country.values()}
    languages = ["it", *sorted(others - {"it"})]
    if code not in languages:
        code = "it"
    try:
        lang = load_language(c.tenant.slug, code)
        t = lang.template(name)
    except ConfigError:
        return None
    opening = t.get("opening") or {}
    if isinstance(opening, str):
        openings = [("Per tutti", opening)]
    else:
        openings = [(CLASS_WORDS.get(k, k), opening[k]) for k in CLASSES if k in opening]
    used = sorted({m.group(1) or m.group(2) for m in PLACEHOLDER_RE.finditer(
        str(t.get("subject", "")) + str(t.get("body", "")))})  # fmt: skip
    return {
        "name": name, "code": code, "languages": languages,
        "subject": highlight(str(t.get("subject", ""))),
        "body": highlight(str(t.get("body", "")).rstrip()),
        "tone": t.get("tone", ""), "allows_legal": bool(t.get("allows_legal")),
        "openings": openings,
        "placeholders": [(p, PLACEHOLDERS.get(p, "dato inserito dal codice")) for p in used],
        "override": f"config/tenants/{c.tenant.slug}/templates/{code}.yaml",
    }  # fmt: skip
