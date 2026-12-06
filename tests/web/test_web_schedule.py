"""Interfaccia web, passo 5b: scadenzario a calendario e a lista, con l'esportazione."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.reporting import schedule as report
from web import auth
from web import context as web_context
from web import main as web
from web.views import schedule as view

DAY = date(2026, 5, 11)  # lunedì
PASSWORD = "una-password-lunga"
WHO = "giulia@lorvani.example"


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg):
    return sync_tenant(session, cfg)


@pytest.fixture
def rates(session, make, tenant):
    """Una rata scaduta (30/4), una imminente (15/5), una futura (30/6), una pagata."""

    def invoice(customer, amount, number, due):
        inv = make.invoice(customer, amount, number=number)
        inv.installments[0].due_date = due
        return inv

    rossi = make.customer(tenant, legal_name="Rossi Impianti S.r.l.")
    verdi = make.customer(tenant, legal_name="=Verdi S.p.A.")
    invoice(rossi, "1000.00", "91/2026", date(2026, 4, 30))
    invoice(rossi, "300.00", "92/2026", date(2026, 5, 15))
    invoice(verdi, "2500.00", "93/2026", date(2026, 6, 30))
    paid = invoice(verdi, "50.00", "94/2026", date(2026, 5, 15))
    make.allocation(paid.installments[0], "50.00",
                    bank_transaction_id=make.payment(tenant, "50.00").id)  # fmt: skip
    session.flush()
    return rossi, verdi


@pytest.fixture
def client(session, monkeypatch):
    def test_db():
        yield session

    monkeypatch.setenv("SOLLECITO_OGGI", DAY.isoformat())
    web.FAILS.clear()
    api.app.dependency_overrides[web_context.db] = test_db
    try:
        yield TestClient(api.app, follow_redirects=False)
    finally:
        api.app.dependency_overrides.clear()


def log_in(client, session, tenant, role="viewer"):
    auth.add_user(session, tenant, WHO, "Giulia Ferri", role, PASSWORD)
    client.post("/accedi", data={"email": WHO, "password": PASSWORD})


def test_tipi_delle_rate(session, cfg, tenant, rates):
    rows = report.due_rows(session, cfg, tenant.id, DAY)
    kinds = {r.line.number: (r.kind, r.days) for r in rows}
    assert kinds == {"91/2026": (report.OVERDUE, -11), "92/2026": (report.SOON, 4),
                     "93/2026": (report.LATER, 50)}  # fmt: skip
    assert report.kind_for(7, 7) == report.SOON and report.kind_for(8, 7) == report.LATER
    assert report.kind_for(0, 7) == report.SOON and report.kind_for(None, 7) == "senza_scadenza"
    assert report.bucket_name("oltre_90") == "oltre 90 giorni"
    assert report.bucket_name("non_scaduto") == "non scaduto"


def test_calendario_del_mese(session, cfg, tenant, rates):
    rows = report.due_rows(session, cfg, tenant.id, DAY)
    weeks = report.month_grid(rows, 2026, 5, DAY)
    days = {x.day: x for w in weeks for x in w}
    assert all(len(w) == 7 for w in weeks) and weeks[0][0].day == date(2026, 4, 27)
    assert days[date(2026, 4, 30)].kind == report.OVERDUE and not days[date(2026, 4, 30)].in_month
    soon = days[date(2026, 5, 15)]
    assert (soon.total, soon.count, soon.kind) == (Decimal("300.00"), 1, report.SOON)
    assert days[DAY].is_today and days[DAY].count == 0


def test_filtri(cfg):
    today = DAY
    f = view.Filters.parse({"vista": "lista", "scheda": "boh", "mese": "2026-13",
                            "min": "1.000,00", "max": "x", "cliente": "abc"}, today)  # fmt: skip
    assert (f.view, f.tab, f.month, f.low, f.high, f.customer_id) == (
        "lista",
        "tutte",
        date(2026, 5, 1),
        Decimal("1000.00"),
        None,
        None,
    )
    assert f.url() == "/scadenzario?vista=lista&min=1000.00"
    cal = view.Filters.parse({"mese": "2026-12"}, today)
    assert cal.month_url(1) == "/scadenzario?mese=2027-01"
    assert cal.month_url(-12) == "/scadenzario?mese=2025-12"


def test_pagina_calendario(client, session, tenant, rates):
    log_in(client, session, tenant)
    r = client.get("/scadenzario")
    assert r.status_code == 200
    for text in ("Maggio 2026", "Scadute", "Imminenti", "In attesa di pagamento", "1.000,00 €",
                 "Prossimi 7 giorni", "92/2026"):  # fmt: skip
        assert text in r.text
    day = client.get("/scadenzario?mese=2026-06&giorno=2026-06-30").text
    assert "Giugno 2026" in day and "93/2026" in day and "2.500,00 €" in day


def test_pagina_lista(client, session, tenant, rates):
    rossi, _ = rates
    log_in(client, session, tenant)
    page = client.get("/scadenzario?vista=lista&scheda=scadute").text
    results = page.split('id="schedule-results"')[1]
    assert "91/2026" in results and "92/2026" not in results and "94/2026" not in results
    waiting = client.get("/scadenzario?vista=lista&scheda=attesa").text.split(
        'id="schedule-results"')[1]  # fmt: skip
    assert "92/2026" in waiting and "93/2026" in waiting and "91/2026" not in waiting
    some = client.get(f"/scadenzario?vista=lista&cliente={rossi.id}&min=500").text
    some = some.split('id="schedule-results"')[1]
    assert "91/2026" in some and "92/2026" not in some and "93/2026" not in some
    period = client.get("/scadenzario?vista=lista&dal=2026-05-01&al=2026-05-31").text
    period = period.split('id="schedule-results"')[1]
    assert "92/2026" in period and "91/2026" not in period and "93/2026" not in period


def test_esportazione_con_le_fasce(client, session, tenant, rates):
    log_in(client, session, tenant)
    csv = client.get("/scadenzario/esporta?vista=lista").content.decode("utf-8-sig")
    lines = csv.strip().split("\r\n")
    assert lines[0].startswith("Cliente;Fattura;Rata") and len(lines) == 4
    assert "1-30 giorni" in csv and "non scaduto" in csv and "'=Verdi S.p.A." in csv
    only = client.get("/scadenzario/esporta?vista=lista&scheda=scadute").content.decode("utf-8-sig")
    assert only.count("\r\n") == 2 and "91/2026" in only
