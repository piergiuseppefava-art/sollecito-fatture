"""Guardia permanente: gli elenchi dell'interfaccia (fatture, scadenzario, clienti) danno
le stesse righe, nello stesso ordine, con gli stessi conteggi e totali del riferimento.

Il riferimento è lo stato calcolato in Python (`invoice_rows`, `due_rows`, `customer_rows`)
filtrato, ordinato e paginato da una copia congelata del codice di oggi (2026-12-12). Se le
pagine passano a filtri e paginazione nel database (blocco 2 della terza revisione), questo
test resta: confronta lo stato calcolato in Python con quello in SQL.

Dati: il dataset sintetico ridotto, più i casi che servono a toccare ogni stato
(contestazione, sollecito eseguito, promessa, sospensione, cliente escluso) e nomi in
maiuscolo con accenti e ß (ordinamento e ricerca non solo ASCII).
"""

import re
from collections import Counter
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text
from starlette.datastructures import QueryParams

from app.config import load_tenant_config, sync_tenant
from app.dunning import manual
from app.dunning.engine import run_day
from app.importers import cli
from app.models import Customer, DunningAction, Invoice
from app.models.enums import ActionKind, ActionStatus, HoldReason
from app.reporting import customers as customer_report
from app.reporting import invoices as invoice_report
from app.reporting.customers import customer_rows
from app.reporting.invoices import invoice_rows
from app.reporting.schedule import SOON, due_rows, month_grid
from web.views import customers as customers_view
from web.views import invoices as invoices_view
from web.views import schedule as schedule_view

DAY = date(2026, 4, 30)  # fine del dataset ridotto
WHO = "Giulia Ferri"
NAMES = ["SOCIETÀ ÉLITE S.R.L.", "Straße Bau GmbH", "àbaco srl", "ÉLAN SPA", "Zeta Ufficio"]


@pytest.fixture
def world(session, small_dataset):
    cfg = load_tenant_config("lorvani")
    tenant = sync_tenant(session, cfg)
    cli.import_dataset(session, cfg, tenant, small_dataset)  # anche riconciliazione
    # Schema appena creato e dati non ancora salvati: senza statistiche il pianificatore
    # sceglie piani pessimi (9 secondi invece di 25 ms per invoice_rows).
    session.execute(text("ANALYZE"))
    customers = list(session.scalars(select(Customer).where(Customer.tenant_id == tenant.id)
                                     .order_by(Customer.id)))  # fmt: skip
    for c, name in zip(customers, NAMES, strict=False):
        c.legal_name = name
    run_day(session, cfg, tenant, DAY, approver=WHO)
    # Un sollecito eseguito: «Sollecito inviato» per le sue fatture.
    action = session.scalar(select(DunningAction).where(
        DunningAction.tenant_id == tenant.id, DunningAction.kind == ActionKind.MESSAGE)
        .order_by(DunningAction.id).limit(1))  # fmt: skip
    assert action is not None
    action.status = ActionStatus.DONE
    rows = invoice_rows(session, cfg, tenant.id, DAY)
    overdue = [r for r in rows if r.days_overdue > 0]
    disputed = session.get(Invoice, overdue[-1].invoice_id)
    manual.dispute_invoice(session, tenant, disputed, WHO, "merce difettosa", on=DAY)
    late_customers = sorted({r.customer_id for r in overdue})
    promised, held, excluded = (session.get(Customer, i) for i in late_customers[:3])
    manual.promise(session, tenant, promised, WHO, date(2026, 5, 15), on=DAY)
    manual.block(session, tenant, held, WHO, "accordo in corso", on=DAY,
                 reason=HoldReason.AGREEMENT)  # fmt: skip
    excluded.erp_code = excluded.erp_code or "ESCLUSO"
    cfg = replace(cfg, dunning=replace(cfg.dunning, excluded_customers={excluded.erp_code: ""}))
    session.flush()
    c = SimpleNamespace(db=session, cfg=cfg, tenant=tenant, day=DAY)
    # Che il dataset tocchi davvero ogni stato: altrimenti il confronto direbbe poco.
    seen = {r.status for r in invoice_rows(session, cfg, tenant.id, DAY)}
    assert set(invoice_report.STATUSES) <= seen
    seen = {r.status for r in customer_rows(session, cfg, tenant.id, DAY)}
    assert set(customer_report.STATUSES) <= seen
    return c


# --- riferimento: copia congelata del filtro, dell'ordinamento e della paginazione ----------

_NUM = re.compile(r"\d+")


def number_key(number: str) -> tuple:
    parts = [int(x) for x in _NUM.findall(number)]
    year = next((p for p in reversed(parts) if p > 1900), 0)
    return (year, parts[0] if parts else 0, number)


def page_of(rows: list, page: int, per_page: int) -> tuple[list, int, int]:
    pages = max(1, -(-len(rows) // per_page))
    page = min(page, pages)
    start = (page - 1) * per_page
    return rows[start : start + per_page], page, pages


INVOICE_KEYS = {
    "numero": lambda r: number_key(r.number),
    "cliente": lambda r: (r.customer_name.casefold(), number_key(r.number)),
    "emissione": lambda r: (r.issue_date, number_key(r.number)),
    "scadenza": lambda r: (r.due_date or date.max, number_key(r.number)),
    "importo": lambda r: (r.total, number_key(r.number)),
    "residuo": lambda r: (r.residual, number_key(r.number)),
    "ritardo": lambda r: (r.days_overdue, r.residual),
    "stato": lambda r: (invoice_report.STATUSES.index(r.status), number_key(r.number)),
    "sollecito": lambda r: (r.last_dunning_on or date.min, number_key(r.number)),
}


def reference_invoices(rows, params: QueryParams) -> dict:
    f = invoices_view.Filters.parse(params)
    base = rows
    if f.q:
        q = f.q.casefold()
        base = [r for r in base if q in r.number.casefold() or q in r.customer_name.casefold()]
    if f.customer_id:
        base = [r for r in base if r.customer_id == f.customer_id]
    if f.start or f.end:

        def when(r):
            return r.issue_date if f.field == "emissione" else r.due_date

        base = [r for r in base if (d := when(r)) is not None
                and (f.start is None or d >= f.start)
                and (f.end is None or d <= f.end)]  # fmt: skip
    if f.open_only:
        base = [r for r in base if r.status in invoice_report.OPEN_STATUSES]
    chosen = [r for r in base if r.status in f.statuses] if f.statuses else base
    key = INVOICE_KEYS[f.sort]
    chosen = sorted(chosen, key=lambda r: (key(r), r.invoice_id), reverse=f.desc)
    shown, page, pages = page_of(chosen, f.page, f.per_page)
    return {
        "rows": shown, "total": len(chosen), "page": page, "pages": pages,
        "counts": Counter(r.status for r in base), "all_count": len(rows),
        "filtered_total": sum((r.total for r in chosen), Decimal("0.00")),
        "filtered_residual": sum((r.residual for r in chosen), Decimal("0.00")),
        "customers": sorted({(r.customer_id, r.customer_name) for r in rows},
                            key=lambda x: x[1].casefold()),
    }  # fmt: skip


def candidate_invoices(c, params: QueryParams) -> dict:
    d = invoices_view.list_context(c, params)
    p = d["page"]
    return {
        "rows": p.rows, "total": p.total, "page": p.page, "pages": p.pages,
        "counts": d["counts"], "all_count": d["all_count"],
        "filtered_total": d["filtered_total"], "filtered_residual": d["filtered_residual"],
        "customers": d["customers"],
    }  # fmt: skip


SCHEDULE_KEYS = {
    "scadenza": lambda r: (r.due or date.max, r.customer_name.casefold()),
    "cliente": lambda r: (r.customer_name.casefold(), r.due or date.max),
    "residuo": lambda r: (r.line.residual, r.due or date.max),
}


def _residual(rows) -> Decimal:
    return sum((r.line.residual for r in rows), Decimal("0"))


def reference_schedule(rows, params: QueryParams, today: date) -> dict:
    f = schedule_view.Filters.parse(params, today)
    base = rows
    if f.customer_id:
        base = [r for r in base if r.line.customer_id == f.customer_id]
    if f.low is not None:
        base = [r for r in base if r.line.residual >= f.low]
    if f.high is not None:
        base = [r for r in base if r.line.residual <= f.high]
    tabs = schedule_view.TAB_KINDS
    out = {
        "summary": {k: (len(v), _residual(v)) for k, kinds in tabs.items()
                    for v in [[r for r in base if r.kind in kinds]]},
        "open_total": _residual(base), "open_count": len(base),
        "customers": sorted({(r.line.customer_id, r.customer_name) for r in rows},
                            key=lambda x: x[1].casefold()),
    }  # fmt: skip
    if f.view == "lista":
        listed = [r for r in base if (not f.start or (r.due and r.due >= f.start))
                  and (not f.end or (r.due and r.due <= f.end))]  # fmt: skip
        chosen = [r for r in listed if r.kind in tabs[f.tab]] if f.tab in tabs else listed
        key = SCHEDULE_KEYS[f.sort]
        chosen = sorted(chosen, key=lambda r: (key(r), r.line.installment_id), reverse=f.desc)
        shown, page, pages = page_of(chosen, f.page, f.per_page)
        counts = {k: len([r for r in listed if r.kind in kinds]) for k, kinds in tabs.items()}
        counts["tutte"] = len(listed)
        out |= {"rows": shown, "total": len(chosen), "page": page, "pages": pages,
                "tab_counts": counts, "listed_total": _residual(chosen)}  # fmt: skip
    else:
        weeks = month_grid(base, f.month.year, f.month.month, today)
        in_month = [x for w in weeks for x in w if x.in_month]
        out |= {
            "weeks": weeks, "month_total": sum((x.total for x in in_month), Decimal("0")),
            "month_count": sum(x.count for x in in_month),
            "undated": len([r for r in base if r.due is None]),
            "day_rows": [r for r in base if r.due == f.day] if f.day else [],
            "soon_rows": [r for r in base if r.kind == SOON],
            "cell_max": max((x.total for x in in_month), default=Decimal("0")),
        }  # fmt: skip
    return out


def candidate_schedule(c, params: QueryParams) -> dict:
    d = schedule_view.page_context(c, params)
    keys = ["summary", "open_total", "open_count", "customers"]
    if "page" in d:
        p = d["page"]
        return {k: d[k] for k in keys + ["tab_counts", "listed_total"]} | {
            "rows": p.rows,
            "total": p.total,
            "page": p.page,
            "pages": p.pages,
        }
    return {k: d[k] for k in keys + ["weeks", "month_total", "month_count", "undated",
                                     "day_rows", "soon_rows", "cell_max"]}  # fmt: skip


CUSTOMER_KEYS = {
    "nome": lambda r: r.name.casefold(),
    "insoluto": lambda r: (r.outstanding, r.name.casefold()),
    "scaduto": lambda r: (r.overdue, r.name.casefold()),
    "aperte": lambda r: (r.open_invoices, r.name.casefold()),
    "pagamento": lambda r: (r.last_payment or date.min, r.name.casefold()),
}


def reference_customers(rows, params: QueryParams) -> dict:
    f = customers_view.Filters.parse(params)
    base = rows
    if f.q:
        q = f.q.casefold()
        fields = ("name", "vat", "erp_code", "email")
        base = [r for r in base
                if any(q in (getattr(r, k) or "").casefold() for k in fields)]  # fmt: skip
    chosen = [r for r in base if r.status == f.status] if f.status else base
    key = CUSTOMER_KEYS[f.sort]
    chosen = sorted(chosen, key=lambda r: (key(r), r.id), reverse=f.desc)
    shown, page, pages = page_of(chosen, f.page, f.per_page)
    return {
        "rows": shown, "total": len(chosen), "page": page, "pages": pages,
        "counts": Counter(r.status for r in base),
        "total_outstanding": sum((r.outstanding for r in chosen), Decimal("0")),
        "total_overdue": sum((r.overdue for r in chosen), Decimal("0")),
    }  # fmt: skip


def candidate_customers(c, params: QueryParams) -> dict:
    d = customers_view.list_context(c, params)
    p = d["page"]
    return {
        "rows": p.rows, "total": p.total, "page": p.page, "pages": p.pages,
        "counts": d["counts"], "total_outstanding": d["total_outstanding"],
        "total_overdue": d["total_overdue"],
    }  # fmt: skip


# --- casi --------------------------------------------------------------------------------


def with_pages(query: str, total_pages: int) -> list[str]:
    """La stessa richiesta alla prima pagina, alla seconda, all'ultima e oltre la fine."""
    sep = "&" if query else ""
    return [query] + [f"{query}{sep}pagina={n}" for n in (2, total_pages, total_pages + 5)]


def check(reference, candidate, queries: list[str]) -> int:
    checked = 0
    for query in queries:
        params = QueryParams(query)
        want = reference(params)
        for q in with_pages(query, want["pages"]) if "pages" in want else [query]:
            params = QueryParams(q)
            assert candidate(params) == reference(params), q
            checked += 1
    return checked


def test_fatture(world):
    c = world
    rows = invoice_rows(c.db, c.cfg, c.tenant.id, c.day)
    some = sorted(rows, key=lambda r: r.invoice_id)
    customer = next(r.customer_id for r in some if r.customer_name == NAMES[1])
    filters = [
        "", "aperte=1", f"cliente={customer}", "q=società", "q=SOCIETÀ", "q=straße",
        "q=STRASSE", "q=élan", "q=/2026", "q=%25", "q=_",
        "campo=emissione&dal=2026-02-01&al=2026-03-31", "campo=scadenza&dal=2026-04-01",
        "campo=scadenza&al=2026-04-30", "dal=2026-03-01&aperte=1&q=a",
    ] + [f"stato={s}" for s in invoice_report.STATUSES] + [
        f"stato={invoice_report.OVERDUE}&stato={invoice_report.DUNNED}",
        f"stato={invoice_report.PAID}&righe=50",
    ]  # fmt: skip
    sorts = [f"ordina={k}&verso={v}" for k in invoices_view.SORT_KEYS for v in ("asc", "desc")]
    queries = filters + sorts + [f"{s}&aperte=1&q=a&righe=50" for s in sorts]
    checked = check(lambda p: reference_invoices(rows, p), lambda p: candidate_invoices(c, p),
                    queries)  # fmt: skip
    assert checked > 150


def test_scadenzario(world):
    c = world
    rows = due_rows(c.db, c.cfg, c.tenant.id, c.day)
    customer = next(r.line.customer_id for r in rows if r.customer_name == NAMES[0])
    edge = sorted(r.line.residual for r in rows)[len(rows) // 2]  # un residuo vero: i confini
    lists = ["vista=lista", f"vista=lista&cliente={customer}", "vista=lista&min=1000",
             "vista=lista&max=500", "vista=lista&min=100&max=5000",
             "vista=lista&dal=2026-05-01&al=2026-06-30", "vista=lista&dal=2026-06-01",
             f"vista=lista&min={edge}", f"vista=lista&max={edge}",
             f"vista=lista&min={edge}&max={edge}", f"min={edge}"] + [
        f"vista=lista&scheda={t}" for t in schedule_view.TABS
    ] + [f"vista=lista&ordina={k}&verso={v}" for k in schedule_view.SORT_KEYS
         for v in ("asc", "desc")] + [
        f"vista=lista&scheda=attesa&min=100&ordina={k}&verso=desc&righe=50"
        for k in schedule_view.SORT_KEYS
    ]  # fmt: skip
    calendar = ["", "mese=2026-05", "mese=2026-05&giorno=2026-05-15", "mese=2026-04",
                f"mese=2026-06&cliente={customer}", "min=1000"]  # fmt: skip
    checked = check(lambda p: reference_schedule(rows, p, c.day),
                    lambda p: candidate_schedule(c, p), lists + calendar)  # fmt: skip
    assert checked > 60


def test_clienti(world):
    c = world
    rows = customer_rows(c.db, c.cfg, c.tenant.id, c.day)
    filters = ["", "q=società", "q=STRASSE", "q=straße", "q=élan", "q=%25", "q=it"] + [
        f"stato={s}" for s in customer_report.STATUSES
    ] + ["righe=50", "righe=100"]  # fmt: skip
    sorts = [f"ordina={k}&verso={v}" for k in customers_view.SORT_KEYS for v in ("asc", "desc")]
    queries = filters + sorts + [f"{s}&q=a" for s in sorts]
    checked = check(lambda p: reference_customers(rows, p),
                    lambda p: candidate_customers(c, p), queries)  # fmt: skip
    assert checked > 40
