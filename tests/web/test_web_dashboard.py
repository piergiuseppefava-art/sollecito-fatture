"""Interfaccia web, passo 2: stato delle fatture, numeri della dashboard, grafici, azioni rapide."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.dunning.engine import run_day
from app.models import Contact, DunningAction, Hold
from app.models.enums import ActionKind, ActionStatus, HoldReason
from app.reporting import invoices as inv
from app.reporting.dashboard import dashboard
from web import auth, charts
from web import context as web_context
from web import main as web
from web.views import dashboard as view

D = Decimal
DAY = date(2026, 5, 11)
PASSWORD = "una-password-lunga"


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg, make):
    t = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, t)
    return t


@pytest.fixture
def customer(session, make, tenant):
    c = make.customer(tenant, erp_code="C9001", country="IT", legal_name="Rossi Impianti S.r.l.")
    session.add(Contact(tenant_id=tenant.id, customer_id=c.id, role="administration",
                        email="amm@rossi.example", is_primary=True))  # fmt: skip
    session.flush()
    return c


def status_of(rows, number):
    return next(r for r in rows if r.number == number)


# --- stato delle fatture ----------------------------------------------------------------------


def test_stati_delle_fatture_nell_ordine_deciso(session, make, cfg, tenant, customer):
    other = make.customer(tenant, legal_name="Bianchi S.p.A.")
    paid = make.invoice(customer, "100.00", number="1/2026")
    make.allocation(paid.installments[0], "100.00",
                    bank_transaction_id=make.payment(tenant, "100.00").id)  # fmt: skip
    make.invoice(customer, "200.00", number="2/2026")  # scaduta il 30/4
    part = make.invoice(customer, "300.00", number="3/2026")
    part.installments[0].due_date = date(2026, 6, 30)
    make.allocation(part.installments[0], "50.00",
                    bank_transaction_id=make.payment(tenant, "50.00").id)  # fmt: skip
    soon = make.invoice(customer, "400.00", number="4/2026")
    soon.installments[0].due_date = DAY.replace(day=DAY.day + cfg.scheduling.due_soon_days)
    later = make.invoice(customer, "500.00", number="5/2026")
    later.installments[0].due_date = date(2026, 7, 31)
    make.credit_note(customer, "10.00")  # le note di credito non sono fatture da incassare
    disputed = make.invoice(other, "600.00", number="6/2026")
    session.add(
        Hold(
            tenant_id=tenant.id,
            customer_id=other.id,
            invoice_id=disputed.id,
            reason=HoldReason.DISPUTE,
            starts_on=date(2026, 5, 1),
            created_by="test",
        )
    )
    session.flush()  # fmt: skip

    rows = inv.invoice_rows(session, cfg, tenant.id, DAY)
    assert {r.number: r.status for r in rows} == {
        "1/2026": inv.PAID, "2/2026": inv.OVERDUE, "3/2026": inv.PARTIAL,
        "4/2026": inv.DUE_SOON, "5/2026": inv.OPEN, "6/2026": inv.DISPUTED,
    }  # fmt: skip
    late = status_of(rows, "2/2026")
    assert (late.days_overdue, late.residual) == (11, D("200.00"))
    assert late.next_action == "Sollecito alla prossima esecuzione"
    assert status_of(rows, "3/2026").residual == D("250.00")
    assert status_of(rows, "6/2026").next_action == "Ferma: contestazione"
    assert status_of(rows, "1/2026").next_action == "Nessuna: pagata"


def test_sollecito_inviato_e_approvazione(session, make, cfg, tenant, customer):
    make.invoice(customer, "1000.00", number="77/2026")
    run_day(session, cfg, tenant, DAY)
    action = session.scalars(
        select(DunningAction).where(DunningAction.kind == ActionKind.MESSAGE)
    ).one()
    row = status_of(inv.invoice_rows(session, cfg, tenant.id, DAY), "77/2026")
    assert row.status == inv.OVERDUE  # proposto, non ancora inviato
    assert row.next_action.startswith("Approva: ")
    action.status, action.decided_by, action.decided_on = ActionStatus.DONE, "test", DAY
    session.flush()
    row = status_of(inv.invoice_rows(session, cfg, tenant.id, DAY), "77/2026")
    assert row.status == inv.DUNNED
    assert (row.last_dunning_on, row.last_dunning_level) == (action.planned_on, action.level)


# --- numeri della dashboard ------------------------------------------------------------------


def test_numeri_principali(session, make, cfg, tenant, customer):
    make.invoice(customer, "1000.00", "220.00", number="77/2026")  # scadute il 30/4
    later = make.invoice(customer, "500.00", number="78/2026")
    later.installments[0].due_date = date(2026, 7, 31)
    tx = make.payment(tenant, "300.00", booking_date=date(2026, 5, 4))
    make.allocation(later.installments[0], "300.00", bank_transaction_id=tx.id)
    d = dashboard(session, cfg, tenant.id, DAY)
    k = {x.key: x for x in d.kpis}
    assert k["open"].value == D("1420.00")  # 1220 scaduti + 200 da scadere
    assert (k["late_count"].value, k["overdue"].value) == (1, D("1220.00"))
    assert k["collected"].value == D("300.00")  # incassato dal 1/5
    assert k["sent"].value == 0
    assert k["recovered"].value is None  # nessuna fattura sollecitata: niente percentuale
    assert d.collected[-1].partial and d.collected[-1].value == D("300.00")
    assert [a.number for a in d.attention] == ["77/2026"]
    counts = {s.status: s.count for s in d.statuses}
    assert counts[inv.OVERDUE] == 1 and counts[inv.PARTIAL] == 1


def test_numero_principale_scritto(session, make, cfg, tenant, customer):
    make.invoice(customer, "1500000.00", number="1/2026")
    k = view.kpi_view(dashboard(session, cfg, tenant.id, DAY).kpis[0])
    assert (k.value, k.unit) == ("1,50", "mln €")
    assert k.direction in {"up", "down", "flat"} and k.tip


# --- grafici -----------------------------------------------------------------------------------


def test_assi_puliti():
    assert charts.nice_ticks(743_389) == [0, 200_000, 400_000, 600_000, 800_000]
    assert charts.nice_ticks(0) == [0.0, 1.0]
    assert charts.axis_eur(2_500_000) == "2,5 mln" and charts.axis_eur(200_000) == "200k"


def test_grafico_a_colonne_con_suggerimento_e_testo_protetto():
    pts = [charts.Point("apr 26", D("100.00"), "Aprile 2026", "100,00 €"),
           charts.Point("mag 26", D("0.00"), "Maggio <b>2026</b>", "0,00 €", note="fino al 11/05",
                        muted=True)]  # fmt: skip
    svg = str(charts.responsive(charts.columns, pts, "Incassato"))
    assert svg.count("<svg") == 2 and "chart-wide" in svg and "chart-compact" in svg
    assert 'data-tt-value="100,00 €"' in svg and 'tabindex="0"' in svg
    assert "<b>2026</b>" not in svg and "&lt;b&gt;" in svg  # testo dei dati sempre con escape
    assert svg.count('class="bar"') == 2  # una colonna disegnata per misura; lo zero no


# --- pagina e azioni ----------------------------------------------------------------------------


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


def log_in(client, session, tenant, role="operator") -> str:
    auth.add_user(session, tenant, "giulia@lorvani.example", "Giulia Ferri", role, PASSWORD)
    client.post("/accedi", data={"email": "giulia@lorvani.example", "password": PASSWORD})
    page = client.get("/")
    return page.text.split('"X-CSRF-Token": "')[1].split('"')[0]


def test_la_dashboard_si_apre(client, session, tenant, customer, make):
    make.invoice(customer, "1000.00", number="77/2026")
    log_in(client, session, tenant)
    r = client.get("/")
    assert r.status_code == 200
    for text in ("Buongiorno, Giulia", "Da incassare", "Fatture scadute", "Insoluti",
                 "Solleciti inviati", "Incassato nel mese", "Fatture recuperate",
                 "Evoluzione degli insoluti", "Fatture per stato", "Vedi i dati",
                 "Fatture che richiedono attenzione", "Attività recenti",
                 "Azioni rapide"):  # fmt: skip
        assert text in r.text
    assert "77/2026" in r.text and "Rossi Impianti S.r.l." in r.text
    assert "<script>" not in r.text  # niente codice nella pagina: lo vieta la CSP


def test_prepara_i_solleciti(client, session, tenant, customer, make):
    make.invoice(customer, "1000.00", number="77/2026")
    csrf = log_in(client, session, tenant)
    r = client.post("/azioni/prepara-solleciti", headers={"X-CSRF-Token": csrf,
                                                          "HX-Request": "true"})  # fmt: skip
    assert r.status_code == 200
    assert "da approvare" in r.headers["HX-Trigger"]
    assert session.scalars(select(DunningAction)).first() is not None
    assert "Approva:" in r.text  # la pagina tornata mostra già la prossima azione


def test_azioni_rapide_vietate_in_sola_lettura(client, session, tenant, customer, make):
    make.invoice(customer, "1000.00", number="77/2026")
    csrf = log_in(client, session, tenant, role="viewer")
    r = client.post("/azioni/prepara-solleciti", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 403
    assert session.scalars(select(DunningAction)).first() is None
    assert client.post("/azioni/prepara-solleciti").status_code == 403  # senza codice CSRF


def test_messaggio_delle_risposte():
    assert view.received_text({}, 0) == "Nessuna risposta nuova"
    got = {("salvata", "cliente"): 2, ("duplicata", "-"): 3, ("ignorata", "spam"): 1}
    assert view.received_text(got, 2) == "2 risposte nuove, 2 classificate"
