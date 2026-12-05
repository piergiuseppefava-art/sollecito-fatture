"""Incassi: coda da verificare con le decisioni, movimenti, IBAN, estratti conto e
caricamento degli estratti.

Le decisioni passano da `app.reconciliation.manual` (con l'autore); gli importi dell'abbinamento
a mano arrivano dal modulo come testo e diventano `Decimal`, mai float. Nessun abbinamento
automatico nuovo da qui: «Riconcilia ora» lancia lo stesso motore dei comandi, che nel dubbio
mette in coda.
"""

from collections import Counter
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode

from app import pipeline
from app.models import BankTransaction, Customer, Invoice
from app.models.enums import CREDIT_NOTE_TYPES
from app.receivables.aging import installment_lines
from app.receivables.apply import update_schedule
from app.reconciliation import manual
from app.reconciliation.engine import RunResult, reconcile
from app.reconciliation.llm import proposer_from_config
from app.reporting.invoices import customer_names
from app.reporting.payments import (
    CATEGORY_WORDS,
    OUTCOME_WORDS,
    MovementRow,
    movement_rows,
    queue_rows,
    statements_state,
    suggested_ibans,
)
from web.context import Ctx
from web.formats import plural
from web.views.customers import parse_amount
from web.views.invoices import PER_PAGE, paginate

TABS = {"verifica": "Da verificare", "movimenti": "Movimenti", "iban": "IBAN da confermare",
        "estratti": "Estratti conto"}  # fmt: skip
STATES = {  # filtro dei movimenti → esiti della riconciliazione
    "abbinati": ("Abbinati", {"matched"}),
    "verifica": ("Da verificare", {"proposed", "queued"}),
    "ignorati": ("Non pagano fatture", {"ignored"}),
    "altri": ("Stornati e collegati", {"reversed", "refunded", "linked"}),
    "nuovi": ("Non elaborati", {None}),
}
SIGNS = {"entrate": "Solo entrate", "uscite": "Solo uscite"}
STATEMENT_FILES = (".csv", ".xml")
MAX_STATEMENT = 20 * 1024 * 1024


def _date(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


@dataclass
class MovementFilters:
    q: str = ""
    state: str = ""
    account: str = ""
    sign: str = ""
    start: date | None = None
    end: date | None = None
    page: int = 1
    per_page: int = 25

    @classmethod
    def parse(cls, params) -> "MovementFilters":
        f = cls(q=(params.get("q") or "").strip()[:100])
        f.state = params.get("stato") if params.get("stato") in STATES else ""
        f.account = (params.get("conto") or "")[:40]
        f.sign = params.get("segno") if params.get("segno") in SIGNS else ""
        f.start, f.end = _date(params.get("dal")), _date(params.get("al"))
        try:
            f.page = max(1, int(params.get("pagina") or 1))
        except ValueError:
            f.page = 1
        if (params.get("righe") or "").isdigit() and int(params["righe"]) in PER_PAGE:
            f.per_page = int(params["righe"])
        return f

    def params(self) -> list[tuple[str, str]]:
        out = [("scheda", "movimenti")]
        for key, value in (("q", self.q), ("stato", self.state), ("conto", self.account),
                           ("segno", self.sign)):  # fmt: skip
            if value:
                out.append((key, value))
        for key, value in (("dal", self.start), ("al", self.end)):
            if value:
                out.append((key, value.isoformat()))
        if self.per_page != 25:
            out.append(("righe", str(self.per_page)))
        if self.page > 1:
            out.append(("pagina", str(self.page)))
        return out

    def url(self, **change) -> str:
        return "/incassi?" + urlencode(replace(self, **change).params())

    @property
    def active(self) -> bool:
        return bool(self.q or self.state or self.account or self.sign or self.start or self.end)


def apply(rows: list[MovementRow], f: MovementFilters, with_state: bool = True):
    out = rows
    if f.q:
        q = f.q.casefold()
        out = [r for r in out if any(q in (x or "").casefold() for x in (
            r.tx.payer_name, r.tx.description, r.customer_name, r.tx.payer_iban,
            *(n for _, n in r.invoices)))]  # fmt: skip
    if f.account:
        out = [r for r in out if r.account == f.account]
    if f.sign:
        out = [r for r in out if (r.tx.amount > 0) == (f.sign == "entrate")]
    if f.start:
        out = [r for r in out if r.tx.booking_date >= f.start]
    if f.end:
        out = [r for r in out if r.tx.booking_date <= f.end]
    if with_state and f.state:
        out = [r for r in out if r.outcome in STATES[f.state][1]]
    return out


def open_lines(c: Ctx, customer_id: int):
    """Rate aperte del cliente, per l'abbinamento a mano (la più vecchia prima)."""
    return [x for x in installment_lines(c.db, c.cfg, c.tenant.id, c.day, customer_id=customer_id,
                                         open_only=True)
            if x.residual > 0 and x.document_type not in CREDIT_NOTE_TYPES]  # fmt: skip


@dataclass
class Focus:
    """Arrivo dalla fattura («Abbina un incasso»): la coda mostra il suo cliente."""

    invoice: Invoice
    customer: Customer


def focus_for(c: Ctx, params) -> Focus | None:
    raw = params.get("fattura") or ""
    if not raw.isdigit():
        return None
    invoice = c.db.get(Invoice, int(raw))
    if invoice is None or invoice.tenant_id != c.tenant.id:
        return None
    return Focus(invoice, c.db.get(Customer, invoice.customer_id))


def page_context(c: Ctx, params) -> dict:
    tab = params.get("scheda") if params.get("scheda") in TABS else "verifica"
    queue = queue_rows(c.db, c.cfg, c.tenant, c.day)
    ibans = suggested_ibans(c.db, c.tenant.id)
    statements = statements_state(c.db, c.cfg, c.tenant, c.day)
    focus = focus_for(c, params)
    if focus is not None:
        tab = "verifica"
    data = {
        "tab": tab, "tabs": TABS, "focus": focus, "statements": statements,
        "counts": {"verifica": len(queue), "movimenti": None, "iban": len(ibans),
                   "estratti": len(statements.problems) or None},
        "outcome_words": OUTCOME_WORDS, "category_words": CATEGORY_WORDS,
        "accounts": [a.key for a in c.cfg.bank_accounts],
    }  # fmt: skip
    if tab == "verifica":
        shown = queue
        if focus is not None:
            mine = {None, focus.customer.id}
            shown = [r for r in queue if (r.item.customer and r.item.customer.id) in mine]
        names = customer_names(c.db, c.tenant.id)
        data |= {
            "queue": shown, "queue_total": len(queue),
            "customers": sorted(names.items(), key=lambda x: x[1].casefold()),
            "lines": {r.tx.id: open_lines(c, r.item.customer.id) for r in shown
                      if not r.item.proposals and r.item.customer is not None},
        }  # fmt: skip
    elif tab == "movimenti":
        f = MovementFilters.parse(params)
        rows = movement_rows(c.db, c.cfg, c.tenant.id, c.day)
        base = apply(rows, f, with_state=False)
        counts = Counter(k for r in base for k, (_, outs) in STATES.items() if r.outcome in outs)
        chosen = apply(base, f)
        data |= {
            "f": f, "states": STATES, "signs": SIGNS, "state_counts": counts,
            "page": paginate(chosen, f), "per_page_options": PER_PAGE,
            "in_total": sum((r.tx.amount for r in chosen if r.tx.amount > 0), Decimal("0")),
            "out_total": sum((r.tx.amount for r in chosen if r.tx.amount < 0), Decimal("0")),
        }  # fmt: skip
    elif tab == "iban":
        data["ibans"] = ibans
    return data


# --- decisioni ---------------------------------------------------------------------------


def allocation_targets(c: Ctx, tx_id: int, data) -> list[tuple[int, Decimal]]:
    """Rate scelte e importi dal modulo; controlla residui e totale prima del database."""
    tx = c.db.get(BankTransaction, tx_id)
    if tx is None or tx.tenant_id != c.tenant.id:
        raise manual.ManualError(f"movimento {tx_id} non trovato")
    chosen = [int(x) for x in data.getlist("rata") if str(x).isdigit()]
    if not chosen:
        raise manual.ManualError("scegli almeno una rata pagata da questo movimento")
    customer_id = int(data.get("cliente") or 0)
    residual = {x.installment_id: x for x in open_lines(c, customer_id)}
    targets = []
    for rid in chosen:
        line = residual.get(rid)
        if line is None:
            raise manual.ManualError("una delle rate scelte non è aperta per questo cliente")
        amount = parse_amount(data.get(f"importo-{rid}")) or line.residual
        if amount > line.residual:
            raise manual.ManualError(f"{line.number}: {amount} supera il residuo {line.residual}")
        targets.append((rid, amount))
    total = sum((a for _, a in targets), Decimal("0"))
    if total > tx.amount:
        raise manual.ManualError(f"il totale abbinato ({total}) supera il movimento ({tx.amount})")
    return targets


def reconcile_now(c: Ctx) -> RunResult:
    """Scadenze e riconciliazione dei movimenti nuovi o in coda (lo stesso motore dei comandi;
    l'LLM solo se acceso in configurazione)."""
    update_schedule(c.db, c.cfg, c.tenant)
    return reconcile(c.db, c.cfg, c.tenant, llm=proposer_from_config(c.cfg))


def run_text(run: RunResult) -> str:
    return (
        plural(run.processed, "movimento esaminato", "movimenti esaminati")
        + ", "
        + plural(run.allocations, "abbinamento", "abbinamenti")
    )


class UploadError(ValueError):
    pass


@dataclass
class StatementImport:
    files: list  # FileResult
    runs: list[RunResult]

    @property
    def text(self) -> str:
        status = Counter(r.status for r in self.files)
        parts = []
        if status["importato"]:
            parts.append(plural(status["importato"], "estratto importato", "estratti importati"))
        if status["già importato"]:
            parts.append(plural(status["già importato"], "già presente", "già presenti"))
        if status["rifiutato"]:
            parts.append(plural(status["rifiutato"], "rifiutato", "rifiutati"))
        allocations = sum(r.allocations for r in self.runs)
        parts.append(plural(allocations, "incasso abbinato", "incassi abbinati"))
        return ", ".join(parts)

    @property
    def problems(self) -> list[str]:
        return [f"{r.path.name}: {i.message}" for r in self.files if r.status == "rifiutato"
                for i in r.issues[:2]]  # fmt: skip


def import_statements(c: Ctx, files: list[tuple[str, bytes]], account: str | None,
                      until: date | None) -> StatementImport:  # fmt: skip
    for name, data in files:
        if not name.lower().endswith(STATEMENT_FILES):
            raise UploadError(f"{name}: si caricano solo estratti CSV o camt.053 (XML)")
        if len(data) > MAX_STATEMENT:
            raise UploadError(f"{name}: oltre 20 MB")
    if account and account not in {a.key for a in c.cfg.bank_accounts}:
        raise UploadError(f"conto sconosciuto: {account}")
    results, runs = [], []
    for name, data in files:
        result, run = pipeline.import_bank_statement(c.db, c.cfg, c.tenant, name, data,
                                                     account or None, until)  # fmt: skip
        results.append(result)
        runs.append(run)
    return StatementImport(results, runs)
