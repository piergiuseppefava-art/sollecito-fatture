"""Interfaccia web, passo 5a: elenco clienti con lo stato, scheda e azioni sul cliente."""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import pipeline
from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.dunning.manual import block, promise
from app.models import Contact, DunningCase, Event, Hold, Promise
from app.models.enums import CaseStatus
from app.reporting import customers as report
from web import auth
from web import context as web_context
from web import main as web
from web.views import customers as view

DAY = date(2026, 5, 11)
PASSWORD = "una-password-lunga"
WHO = "giulia@lorvani.example"


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg, make):
    t = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, t)
    return t


@pytest.fixture
def rossi(session, make, tenant):
    """Cliente con una fattura scaduta (30/4) e una pagata in ritardo (il 4/5)."""
    c = make.customer(tenant, erp_code="C9001", legal_name="Rossi Impianti S.r.l.",
                      vat_country="IT", vat_number="01234567890")  # fmt: skip
    session.add(Contact(tenant_id=tenant.id, customer_id=c.id, role="administration",
                        email="amm@rossi.example", phone="02 1234", is_primary=True))  # fmt: skip
    make.invoice(c, "1000.00", number="91/2026", issue_date=date(2026, 3, 1))
    paid = make.invoice(c, "500.00", number="92/2026", issue_date=date(2026, 3, 2))
    make.allocation(paid.installments[0], "500.00",
                    bank_transaction_id=make.payment(tenant, "500.00").id)  # fmt: skip
    session.flush()
    return c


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


def log_in(client, session, tenant, role="operator") -> dict:
    auth.add_user(session, tenant, WHO, "Giulia Ferri", role, PASSWORD)
    client.post("/accedi", data={"email": WHO, "password": PASSWORD})
    csrf = client.get("/").text.split('"X-CSRF-Token": "')[1].split('"')[0]
    return {"X-CSRF-Token": csrf, "HX-Request": "true"}


def toast(r) -> tuple[str, str]:
    t = json.loads(r.headers["HX-Trigger"])["toast"]
    return t["text"], t["kind"]


def row_of(session, cfg, tenant, customer):
    (row,) = report.customer_rows(session, cfg, tenant.id, DAY, only=customer.id)
    return row


# --- dati --------------------------------------------------------------------------------------


def test_riga_del_cliente(session, cfg, tenant, rossi, make):
    clean = make.customer(tenant, legal_name="Bianchi S.p.A.")
    r = row_of(session, cfg, tenant, rossi)
    assert (r.vat, r.email, r.phone, r.open_invoices) == ("IT01234567890", "amm@rossi.example",
                                                          "02 1234", 1)  # fmt: skip
    assert (r.outstanding, r.overdue, r.max_days) == (Decimal("1000.00"), Decimal("1000.00"), 11)
    assert r.last_payment == date(2026, 5, 4) and r.status == report.OVERDUE
    assert row_of(session, cfg, tenant, clean).status == report.OK
    # un pagamento con data contabile dopo il giorno di lavoro non conta ancora
    late = make.invoice(clean, "10.00", number="93/2026")
    make.allocation(late.installments[0], "10.00", bank_transaction_id=make.payment(
        tenant, "10.00", booking_date=date(2026, 6, 1)).id)  # fmt: skip
    assert row_of(session, cfg, tenant, clean).last_payment is None


def test_ordine_degli_stati(session, cfg, tenant, rossi):
    session.add(DunningCase(tenant_id=tenant.id, customer_id=rossi.id, status=CaseStatus.OPEN,
                            opened_on=DAY, current_level="sollecito_2"))  # fmt: skip
    session.flush()
    r = row_of(session, cfg, tenant, rossi)
    assert (r.status, r.status_note) == (report.DUNNING, "Sollecito 2")
    promise(session, tenant, rossi, WHO, date(2026, 5, 20), on=DAY)
    assert row_of(session, cfg, tenant, rossi).status == report.PROMISE
    block(session, tenant, rossi, WHO, "accordo", on=DAY, reason="agreement")
    r = row_of(session, cfg, tenant, rossi)
    assert (r.status, r.status_note) == (report.HELD, "accordo")
    excluded = replace(cfg, dunning=replace(cfg.dunning, excluded_customers={"C9001": "socio"}))
    r = report.customer_rows(session, excluded, tenant.id, DAY, only=rossi.id)[0]
    assert (r.status, r.status_note) == (report.EXCLUDED, "socio")


def test_scheda_e_puntualita(session, cfg, tenant, rossi):
    d = report.customer_detail(session, cfg, tenant.id, rossi.id, DAY)
    assert dict(d.buckets)["1-30"] == Decimal("1000.00") and d.not_due == 0
    # 92/2026 scadeva il 30/4 ed è stata pagata il 4/5: 4 giorni di ritardo
    assert (d.behaviour.paid, d.behaviour.on_time, d.behaviour.average_delay) == (1, 0, 4)
    (p,) = d.payments
    assert (p.on, p.number, p.amount, p.status) == (date(2026, 5, 4), "92/2026",
                                                    Decimal("500.00"), "confermato")  # fmt: skip
    assert report.customer_detail(session, cfg, tenant.id + 999, rossi.id, DAY) is None


def test_importi_e_date_dal_modulo():
    assert view.parse_amount("1.250,50") == Decimal("1250.50")
    assert view.parse_amount("1250.5") == Decimal("1250.5")
    assert view.parse_amount("1.500") == Decimal("1500")  # punto delle migliaia, all'italiana
    assert view.parse_amount("8.000.000") == Decimal("8000000")
    assert view.parse_amount("12.50") == Decimal("12.50")
    assert view.parse_amount("") is None
    for bad in ("abc", "-5", "0", "1,234"):
        with pytest.raises(ValueError):
            view.parse_amount(bad)
    with pytest.raises(ValueError):
        view.parse_date("2026-13-40")


# --- pagine -----------------------------------------------------------------------------------


def test_elenco_filtri_ed_esportazione(client, session, tenant, rossi, make):
    make.customer(tenant, legal_name="=Bianchi S.p.A.")
    log_in(client, session, tenant)
    r = client.get("/clienti")
    assert r.status_code == 200 and "<script>" not in r.text
    for text in ("Rossi Impianti S.r.l.", "IT01234567890", "amm@rossi.example", "04/05/2026",
                 "Scaduto", "In regola"):  # fmt: skip
        assert text in r.text
    page = client.get("/clienti?stato=In+regola").text.split('id="customer-results"')[1]
    assert "Bianchi" in page and "Rossi" not in page
    assert "Rossi" not in client.get("/clienti?q=bianchi").text.split('id="customer-results"')[1]
    f = view.Filters.parse({"stato": "Boh", "ordina": "nome", "verso": "asc", "pagina": "x"})
    assert (f.status, f.sort, f.desc, f.page) == ("", "nome", False, 1)
    assert f.url() == "/clienti?ordina=nome&verso=asc"
    csv = client.get("/clienti/esporta?q=bianchi").content.decode("utf-8-sig")
    assert "'=Bianchi S.p.A." in csv and "Rossi" not in csv


def test_scheda_cliente(client, session, tenant, rossi):
    log_in(client, session, tenant)
    r = client.get(f"/clienti/{rossi.id}")
    assert r.status_code == 200
    for text in ("Totale insoluto", "Scaduto per ritardo", "91/2026", "Ritardo medio",
                 "Nuovo sollecito", "Referenti"):  # fmt: skip
        assert text in r.text
    for tab in view.TABS:
        assert client.get(f"/clienti/{rossi.id}?scheda={tab}").status_code == 200
    payments = client.get(f"/clienti/{rossi.id}?scheda=pagamenti").text
    assert "92/2026" in payments and "confermato" in payments
    assert client.get("/clienti/999999").status_code == 404


def test_nota_e_referenti(client, session, tenant, rossi):
    h = log_in(client, session, tenant)
    r = client.post(f"/clienti/{rossi.id}/nota", headers=h, data={"testo": " "})
    assert r.status_code == 204 and toast(r)[1] == "err"
    r = client.post(f"/clienti/{rossi.id}/nota", headers=h,
                    data={"testo": "pagano a fine mese", "scheda": "note"})  # fmt: skip
    assert toast(r) == ("Nota aggiunta", "ok") and "pagano a fine mese" in r.text
    assert r.headers["HX-Retarget"] == "#shell"
    r = client.post(f"/clienti/{rossi.id}/referente", headers=h,
                    data={"email": "Conta@Rossi.example", "ruolo": "administration",
                          "principale": "1"})  # fmt: skip
    assert toast(r)[1] == "ok"
    new = session.scalars(select(Contact).where(Contact.email == "conta@rossi.example")).one()
    old = session.scalars(select(Contact).where(Contact.email == "amm@rossi.example")).one()
    assert new.is_primary and not old.is_primary
    r = client.post(f"/clienti/{rossi.id}/referente/{old.id}/disattiva", headers=h)
    session.refresh(old)
    assert toast(r)[1] == "ok" and not old.active
    bad = client.post(f"/clienti/{rossi.id}/referente", headers=h, data={"email": "x"})
    assert toast(bad)[1] == "err"
    assert client.post(f"/clienti/{rossi.id}/referente/{old.id}/boh", headers=h).status_code == 404


def test_promessa_e_blocco(client, session, tenant, rossi):
    h = log_in(client, session, tenant)
    r = client.post(f"/clienti/{rossi.id}/promessa", headers=h, data={"data": "2026-05-01"})
    assert "già passata" in toast(r)[0]
    r = client.post(f"/clienti/{rossi.id}/promessa", headers=h,
                    data={"data": "2026-05-20", "importo": "1.000,00",
                          "fonte": "phone"})  # fmt: skip
    assert toast(r)[0].startswith("Promessa registrata: solleciti sospesi fino al 20/05/2026")
    p = session.scalars(select(Promise)).one()
    assert (p.amount, p.created_by) == (Decimal("1000.00"), WHO)
    r = client.post(f"/clienti/{rossi.id}/blocca", headers=h,
                    data={"ragione": "agreement", "motivo": "piano di rientro"})  # fmt: skip
    assert toast(r) == ("Solleciti bloccati fino a revoca", "ok")
    hold = session.scalars(select(Hold)).one()
    r = client.post(f"/clienti/{rossi.id}/sblocca/{hold.id}", headers=h)
    session.refresh(hold)
    assert toast(r)[1] == "ok" and hold.released_by == WHO
    ev = {e.event_type for e in session.scalars(select(Event).where(Event.actor == WHO))}
    assert {"promise_created", "hold_released"} <= ev


def test_blocco_di_un_altro_cliente(client, session, tenant, rossi, make):
    other = make.customer(tenant, legal_name="Verdi S.r.l.")
    hold = block(session, tenant, other, WHO, "x", on=DAY)
    h = log_in(client, session, tenant)
    r = client.post(f"/clienti/{rossi.id}/sblocca/{hold.id}", headers=h)
    session.refresh(hold)
    assert toast(r)[1] == "err" and hold.released_at is None


def test_clienti_in_sola_lettura(client, session, tenant, rossi):
    h = log_in(client, session, tenant, role="viewer")
    page = client.get(f"/clienti/{rossi.id}?scheda=referenti").text
    assert "Aggiungi referente" not in page and "Nuovo sollecito" not in page
    for path in ("nota", "referente", "promessa", "blocca"):
        assert client.post(f"/clienti/{rossi.id}/{path}", headers=h).status_code == 403


def test_promessa_compone_l_avviso(client, session, cfg, tenant, rossi):
    if not cfg.dunning.promise_confirmation.enabled:
        pytest.skip("avviso di conferma spento in configurazione")
    h = log_in(client, session, tenant)
    pipeline.run_engine(session, cfg, tenant, DAY)
    r = client.post(f"/clienti/{rossi.id}/promessa", headers=h, data={"data": "2026-05-20"})
    assert "avviso di conferma" in toast(r)[0]
