"""Interfaccia web, passo 6d: anomalie dei file importati (dalle Fatture)."""

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.models import ImportIssue
from web import auth
from web import context as web_context
from web import main as web

DAY = date(2026, 5, 11)
PASSWORD = "una-password-lunga"
WHO = "giulia@lorvani.example"


@pytest.fixture
def tenant(session):
    return sync_tenant(session, load_tenant_config("lorvani"))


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


@pytest.fixture
def issue(session, make, tenant):
    rossi = make.customer(tenant, legal_name="Rossi Impianti S.r.l.")
    i = ImportIssue(tenant_id=tenant.id, severity="warning", code="rate_non_quadrano",
                    customer_id=rossi.id, message="la somma delle rate non è uguale al totale",
                    details={"documento": "TD01:12/2026"}, fingerprint="a" * 64)  # fmt: skip
    session.add(i)
    session.flush()
    return i


def test_elenco_e_link_dalle_fatture(client, session, tenant, issue):
    log_in(client, session, tenant, "viewer")
    fatture = client.get("/fatture").text
    assert (
        'href="/fatture/anomalie"' in fatture
        and '<span class="tab-count is-hot">1</span>' in fatture
    )
    html = client.get("/fatture/anomalie").text
    assert "Rate non quadrano" in html and "documento TD01:12/2026" in html
    assert "Rossi Impianti S.r.l." in html and "1 anomalia aperta" in html
    assert "Risolta</button>" not in html  # sola lettura


def test_risolta_con_nota(client, session, tenant, issue):
    headers = log_in(client, session, tenant)
    r = client.post(f"/fatture/anomalie/{issue.id}/risolta", data={"nota": " "}, headers=headers)
    assert toast(r) == ("Non fatto: serve una nota: cosa è stato fatto", "err")
    assert issue.resolved_at is None
    r = client.post(f"/fatture/anomalie/{issue.id}/risolta", data={"nota": "corretta nel "
                    "gestionale"}, headers=headers)  # fmt: skip
    assert toast(r) == ("Anomalia segnata come risolta", "ok")
    assert issue.resolved_at is not None and issue.resolved_by == WHO
    assert "Nessuna anomalia aperta" in r.text


def test_sola_lettura_non_risolve(client, session, tenant, issue):
    headers = log_in(client, session, tenant, "viewer")
    r = client.post(f"/fatture/anomalie/{issue.id}/risolta", data={"nota": "x"}, headers=headers)
    assert r.status_code == 403 and issue.resolved_at is None
