"""Guardia permanente degli elenchi (fatture, scadenzario, clienti) e del dettaglio di ogni
fattura: righe, ordine, conteggi, totali, pagine, cronologia e comunicazioni confrontati
con i risultati attesi salvati su file.

I file stanno in `tests/fixtures/elenchi/`, uno per elenco: per ogni richiesta (filtri,
ordinamento, pagina) quello che la pagina mostra, senza id (cambiano da un giro di test
all'altro), una riga per voce, così un cambiamento si legge nel diff di git. Quando una
modifica cambia di proposito ciò che si vede, si rigenerano e si rivede il diff:

    SOLLECITO_AGGIORNA_ATTESI=1 uv run pytest tests/web/test_web_lists_expected.py

Mai in CI: con CI=true la rigenerazione fa fallire il test (una CI che riscrive i propri
risultati attesi non controllerebbe nulla).

Dati: il dataset sintetico ridotto, più i casi che servono a toccare ogni stato
(contestazione, sollecito eseguito, promessa, sospensione, cliente escluso) e nomi in
maiuscolo con accenti e ß (ordinamento e ricerca non solo ASCII). Sostituisce la copia
congelata del codice vecchio (terza revisione, blocco 2).
"""

import json
import os
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text
from starlette.datastructures import QueryParams

from app.config import load_tenant_config, sync_tenant
from app.dunning import manual
from app.dunning.engine import run_day
from app.importers import cli
from app.models import (
    Customer,
    DunningAction,
    DunningActionItem,
    Event,
    Installment,
    Invoice,
    Message,
)
from app.models.enums import (
    ActionKind,
    ActionStatus,
    ActorType,
    HoldReason,
    MessageChannel,
    MessageDirection,
    MessageStatus,
)
from app.reporting import customers as customer_report
from app.reporting import invoices as invoice_report
from app.reporting.customers import customer_rows
from app.reporting.invoice_detail import NOTE_EVENT, invoice_detail
from app.reporting.invoices import invoice_rows
from app.reporting.schedule import due_rows
from web.views import customers as customers_view
from web.views import invoices as invoices_view
from web.views import schedule as schedule_view

EXPECTED = Path(__file__).resolve().parent.parent / "fixtures" / "elenchi"
UPDATE = "SOLLECITO_AGGIORNA_ATTESI"
MENU = "(menu dei clienti)"
DAY = date(2026, 4, 30)  # fine del dataset ridotto
WHO = "Giulia Ferri"
NAMES = ["SOCIETÀ ÉLITE S.R.L.", "Straße Bau GmbH", "àbaco srl", "ÉLAN SPA", "Zeta Ufficio"]


@pytest.fixture
def world(session, small_dataset):
    cfg = load_tenant_config("lorvani")
    tenant = sync_tenant(session, cfg)
    cli.import_dataset(session, cfg, tenant, small_dataset)  # anche riconciliazione
    session.execute(text("ANALYZE"))  # dopo i nomi e i casi qui sotto le stime bastano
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


# --- file dei risultati attesi -----------------------------------------------------------


def updating() -> bool:
    if not os.environ.get(UPDATE):
        return False
    if os.environ.get("CI", "").lower() == "true":
        pytest.fail(f"{UPDATE} in CI: i risultati attesi si rigenerano solo in locale")
    return True


def dump(data: dict) -> str:
    """JSON stabile: chiavi ordinate, indentazione fissa, una riga per voce."""
    return json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def compare(name: str, actual: dict) -> None:
    path = EXPECTED / f"{name}.json"
    if updating():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump(actual), encoding="utf-8")
        return
    if not path.exists():
        pytest.fail(f"mancano i risultati attesi {path}: {UPDATE}=1 per generarli")
    expected = json.loads(path.read_text(encoding="utf-8"))
    assert sorted(actual) == sorted(expected), "richieste diverse (pagine in più o in meno?)"
    for query in sorted(expected):
        assert actual[query] == expected[query], query


def line(*values) -> str:
    """Una voce su una riga: importi come testo, date in ISO, vuoto per i valori assenti."""
    return " | ".join("" if v is None else v.isoformat() if isinstance(v, date) else str(v)
                      for v in values)  # fmt: skip


def money(value) -> str:
    return str(value)


def with_pages(query: str, pages: int) -> list[str]:
    """La stessa richiesta alla prima pagina, alla seconda, all'ultima e oltre la fine."""
    sep = "&" if query else ""
    return [query] + [f"{query}{sep}pagina={n}" for n in (2, pages, pages + 5)]


def collect(queries: list[str], ids: dict[str, int], view) -> dict:
    """Per ogni richiesta (con le sue pagine) ciò che la pagina mostra. Nelle richieste
    `{cliente}` sta per l'id del cliente di prova: nei file resta il segnaposto."""
    out = {}
    for template in queries:
        first = view(QueryParams(template.format(**ids)))
        variants = with_pages(template, first["pagine"]) if "pagine" in first else [template]
        for q in variants:
            out[q] = view(QueryParams(q.format(**ids)))
    # Il menu dei clienti è lo stesso in ogni richiesta: una volta sola nel file.
    menus = [page.pop("clienti") for page in out.values() if "clienti" in page]
    if menus:
        assert all(m == menus[0] for m in menus)
        out[MENU] = menus[0]
    return out


# --- fatture -----------------------------------------------------------------------------


def invoice_page(c, params: QueryParams) -> dict:
    d = invoices_view.list_context(c, params)
    p = d["page"]
    return {
        "righe": [line(r.number, r.customer_name, r.issue_date, r.due_date, money(r.total),
                       money(r.paid), money(r.residual), r.days_overdue, r.status,
                       r.last_dunning_on, r.last_dunning_level, r.next_action)
                  for r in p.rows],
        "totale": p.total, "pagina": p.page, "pagine": p.pages,
        "da": p.first, "a": p.last, "finestra": [n or "…" for n in p.window],
        "per stato": dict(d["counts"]), "tutte": d["all_count"],
        "importo filtrato": money(d["filtered_total"]),
        "residuo filtrato": money(d["filtered_residual"]),
        "clienti": [name for _, name in d["customers"]],
    }  # fmt: skip


INVOICE_QUERIES = [
    "", "aperte=1", "cliente={cliente}", "q=società", "q=SOCIETÀ", "q=straße", "q=STRASSE",
    "q=élan", "q=/2026", "q=%25", "q=_", "campo=emissione&dal=2026-02-01&al=2026-03-31",
    "campo=scadenza&dal=2026-04-01", "campo=scadenza&al=2026-04-30",
    "dal=2026-03-01&aperte=1&q=a",
] + [f"stato={s}" for s in invoice_report.STATUSES] + [
    f"stato={invoice_report.OVERDUE}&stato={invoice_report.DUNNED}",
    f"stato={invoice_report.PAID}&righe=50",
]  # fmt: skip
INVOICE_SORTS = [f"ordina={k}&verso={v}" for k in invoices_view.SORT_KEYS for v in ("asc", "desc")]


def test_fatture(world):
    c = world
    rows = invoice_rows(c.db, c.cfg, c.tenant.id, c.day)
    ids = {"cliente": next(r.customer_id for r in rows if r.customer_name == NAMES[1])}
    queries = INVOICE_QUERIES + INVOICE_SORTS + [f"{s}&aperte=1&q=a&righe=50"
                                                 for s in INVOICE_SORTS]  # fmt: skip
    actual = collect(queries, ids, lambda p: invoice_page(c, p))
    assert len(actual) > 150
    compare("fatture", actual)


# --- scadenzario ---------------------------------------------------------------------------


def due_line(r) -> str:
    x = r.line
    return line(f"{x.number}#{x.seq}", r.customer_name, x.due_date, r.due, money(x.residual),
                r.kind, r.days, x.bucket)  # fmt: skip


def schedule_page(c, params: QueryParams) -> dict:
    d = schedule_view.page_context(c, params)
    out = {
        "riepilogo": {k: [n, money(v)] for k, (n, v) in d["summary"].items()},
        "aperto": money(d["open_total"]), "rate aperte": d["open_count"],
        "clienti": [name for _, name in d["customers"]],
    }  # fmt: skip
    if "page" in d:
        p = d["page"]
        return out | {
            "righe": [due_line(r) for r in p.rows], "totale": p.total, "pagina": p.page,
            "pagine": p.pages, "da": p.first, "a": p.last,
            "per scheda": d["tab_counts"], "residuo elencato": money(d["listed_total"]),
        }  # fmt: skip
    return out | {
        "settimane": [" ".join(f"{x.day.day}:{x.count}:{x.total}:{x.kind or '-'}"
                               + ("*" if x.is_today else "") for x in week)
                      for week in d["weeks"]],
        "mese": [d["month_count"], money(d["month_total"])], "senza scadenza": d["undated"],
        "giorno": [due_line(r) for r in d["day_rows"]],
        "in scadenza": [due_line(r) for r in d["soon_rows"]],
        "massimo del giorno": money(d["cell_max"]),
    }  # fmt: skip


def test_scadenzario(world):
    c = world
    rows = due_rows(c.db, c.cfg, c.tenant.id, c.day)
    ids = {"cliente": next(r.line.customer_id for r in rows if r.customer_name == NAMES[0])}
    edge = sorted(r.line.residual for r in rows)[len(rows) // 2]  # un residuo vero: i confini
    lists = ["vista=lista", "vista=lista&cliente={cliente}", "vista=lista&min=1000",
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
                "mese=2026-06&cliente={cliente}", "min=1000"]  # fmt: skip
    actual = collect(lists + calendar, ids, lambda p: schedule_page(c, p))
    assert len(actual) > 60
    compare("scadenzario", actual)


# --- clienti -------------------------------------------------------------------------------


def customer_page(c, params: QueryParams) -> dict:
    d = customers_view.list_context(c, params)
    p = d["page"]
    return {
        "righe": [line(r.name, r.erp_code, r.vat, r.email, r.open_invoices,
                       money(r.outstanding), money(r.overdue), r.max_days, r.last_payment,
                       r.status, r.status_note) for r in p.rows],
        "totale": p.total, "pagina": p.page, "pagine": p.pages,
        "per stato": dict(d["counts"]),
        "insoluto": money(d["total_outstanding"]), "scaduto": money(d["total_overdue"]),
    }  # fmt: skip


def test_clienti(world):
    c = world
    filters = ["", "q=società", "q=STRASSE", "q=straße", "q=élan", "q=%25", "q=it"] + [
        f"stato={s}" for s in customer_report.STATUSES
    ] + ["righe=50", "righe=100"]  # fmt: skip
    sorts = [f"ordina={k}&verso={v}" for k in customers_view.SORT_KEYS for v in ("asc", "desc")]
    actual = collect(filters + sorts + [f"{s}&q=a" for s in sorts], {},
                     lambda p: customer_page(c, p))  # fmt: skip
    assert len(actual) > 40
    compare("clienti", actual)


# --- dettaglio fattura --------------------------------------------------------------------


def at(hour: int) -> datetime:
    return datetime(2026, 4, 30, hour, tzinfo=UTC)


@pytest.fixture
def detail_world(world):
    """Gli elenchi più ciò che solo il dettaglio mostra, con ore fisse (non quelle della
    macchina, che cambierebbero il file a ogni giro): un sollecito inviato, la risposta e
    la promessa nella stessa pratica, un blocco tolto, una nota."""
    c = world
    action = c.db.scalar(select(DunningAction).where(
        DunningAction.tenant_id == c.tenant.id, DunningAction.status == ActionStatus.DONE,
        DunningAction.kind == ActionKind.MESSAGE))  # fmt: skip
    customer = c.db.get(Customer, action.customer_id)
    common = {
        "tenant_id": c.tenant.id,
        "customer_id": customer.id,
        "dunning_case_id": action.dunning_case_id,
        "channel": MessageChannel.EMAIL,
    }
    sent = Message(
        **common,
        direction=MessageDirection.OUTBOUND,
        status=MessageStatus.SENT,
        subject="Promemoria di pagamento",
        body_text="Gentile cliente, ...\n",
        to_addresses=["amministrazione@cliente.example"],
        sent_at=at(9),
    )
    reply = Message(
        **common,
        direction=MessageDirection.INBOUND,
        status=MessageStatus.CLASSIFIED,
        subject="Re: Promemoria di pagamento",
        body_text="Paghiamo entro il 20 maggio.",
        received_at=at(10),
        from_address="amministrazione@cliente.example",
        classification="promessa",
    )
    c.db.add_all([sent, reply])
    c.db.flush()
    action.message_id = sent.id
    promised = manual.promise(
        c.db, c.tenant, customer, WHO, date(2026, 5, 20), on=DAY, amount=Decimal("100.00")
    )
    promised.created_at = at(11)
    hold = manual.block(c.db, c.tenant, customer, WHO, "verifica interna", on=DAY)
    manual.release(c.db, c.tenant, hold.id, WHO, on=DAY)
    hold.released_at = at(12)
    invoice_id = c.db.scalar(
        select(Installment.invoice_id)
        .join(DunningActionItem, DunningActionItem.installment_id == Installment.id)
        .where(DunningActionItem.action_id == action.id).limit(1))  # fmt: skip
    c.db.add(Event(tenant_id=c.tenant.id, occurred_at=at(13), actor_type=ActorType.USER,
                   actor=WHO, event_type=NOTE_EVENT, entity_type="invoice",
                   entity_id=invoice_id, customer_id=customer.id,
                   reason="Sentito il cliente al telefono"))  # fmt: skip
    c.db.flush()
    return c


def utc(when: datetime | None) -> datetime | None:
    """In UTC: il fuso della sessione di PostgreSQL cambia da una macchina all'altra."""
    return when.astimezone(UTC) if when else None


def detail_page(d) -> dict:
    r = d.row
    return {
        "riga": line(r.customer_name, r.issue_date, money(r.total), money(r.paid),
                     money(r.residual), r.days_overdue, r.status, r.last_dunning_on,
                     r.last_dunning_level, r.next_action),
        "rate": [line(x.seq, x.due_date, money(x.amount), money(x.paid), money(x.residual),
                      x.days_overdue, x.payment_method) for x in d.installments],
        "cronologia": [line(t.on, t.kind, t.title, t.text, t.who, utc(t.at), t.tone, t.amount)
                       for t in d.timeline],
        "comunicazioni": [line("entrata" if m.inbound else "uscita", m.on, utc(m.at), m.channel,
                               m.subject, m.body, m.party, m.status, m.category)
                          for m in d.messages],
        "file": line(d.source_name, d.source_available),
        "contestazioni": [line(h.reason, h.note, h.starts_on) for h in d.disputes],
        "blocchi del cliente": [line(h.reason, h.note, h.starts_on) for h in d.customer_holds],
        "note": [line(utc(n.occurred_at), n.actor, n.reason) for n in d.notes],
    }  # fmt: skip


def test_dettaglio_fatture(detail_world):
    c = detail_world
    invoices = list(c.db.scalars(select(Invoice).where(Invoice.tenant_id == c.tenant.id)
                                 .order_by(Invoice.number, Invoice.id)))  # fmt: skip
    actual = {}
    for inv in invoices:
        key = f"{inv.document_type} {inv.number}"
        assert key not in actual
        d = invoice_detail(c.db, c.cfg, c.tenant.id, inv.id, c.day)
        actual[key] = None if d is None else detail_page(d)
    # Che il confronto tocchi ogni parte della cronologia e le due direzioni dei messaggi.
    pages = [p for p in actual.values() if p]
    kinds = {t.split(" | ")[1] for p in pages for t in p["cronologia"]}
    assert kinds >= {"emissione", "scadenza", "sollecito", "risposta", "promessa", "blocco",
                     "incasso", "nota", "saldo"}, kinds  # fmt: skip
    assert {m.split(" | ")[0] for p in pages for m in p["comunicazioni"]} == {"entrata", "uscita"}
    assert any(p["contestazioni"] for p in pages) and any(p["blocchi del cliente"] for p in pages)
    assert None in actual.values()  # note di credito: nessun dettaglio
    compare("dettaglio-fatture", actual)


# --- la rigenerazione ----------------------------------------------------------------------


def test_rigenerazione_mai_in_ci(monkeypatch):
    monkeypatch.setenv(UPDATE, "1")
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match="in CI"):
        updating()
    monkeypatch.delenv("CI")
    assert updating() is True
    monkeypatch.delenv(UPDATE)
    assert updating() is False


def test_file_stabili():
    """Chiavi ordinate, indentazione fissa, una riga per voce: rileggere e riscrivere un
    file non cambia nulla (i diff di git mostrano solo i cambiamenti veri)."""
    files = sorted(EXPECTED.glob("*.json"))
    assert [f.stem for f in files] == ["clienti", "dettaglio-fatture", "fatture", "scadenzario"]
    for f in files:
        content = f.read_text(encoding="utf-8")
        assert dump(json.loads(content)) == content, f.name
