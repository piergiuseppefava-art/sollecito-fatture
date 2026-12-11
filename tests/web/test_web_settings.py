"""Interfaccia web, passo 6c: impostazioni in sola lettura e cambio della password."""

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.models import Event, LoginAttempt, User, WebSession
from web import auth
from web import context as web_context

DAY = date(2026, 5, 11)
PASSWORD = "una-password-lunga"
NEW = "un'altra-password-lunga"
WHO = "giulia@lorvani.example"


@pytest.fixture
def tenant(session):
    return sync_tenant(session, load_tenant_config("lorvani"))


@pytest.fixture
def client(session, monkeypatch):
    def test_db():
        yield session

    monkeypatch.setenv("SOLLECITO_OGGI", DAY.isoformat())
    api.app.dependency_overrides[web_context.db] = test_db
    try:
        yield TestClient(api.app, follow_redirects=False)
    finally:
        api.app.dependency_overrides.clear()


def log_in(client, session, tenant, role="viewer") -> dict:
    if session.scalar(select(User).where(User.email == WHO)) is None:
        auth.add_user(session, tenant, WHO, "Giulia Ferri", role, PASSWORD)
    client.post("/accedi", data={"email": WHO, "password": PASSWORD})
    csrf = client.get("/").text.split('"X-CSRF-Token": "')[1].split('"')[0]
    return {"X-CSRF-Token": csrf, "HX-Request": "true"}


def toast(r) -> tuple[str, str]:
    t = json.loads(r.headers["HX-Trigger"])["toast"]
    return t["text"], t["kind"]


def test_schede(client, session, tenant):
    log_in(client, session, tenant)
    azienda = client.get("/impostazioni").text
    assert "Via dell&#39;Artigianato 18, 24040 Ciserano (BG)" in azienda
    assert "500.000,00 €" in azienda and "IT 20726040288" in azienda
    conti = client.get("/impostazioni?scheda=conti").text
    assert "IT79J0351211102000483908741" in conti and "indicato per i bonifici" in conti
    assert "Mailpit (prova, nessuna email reale)" in conti and "italiano, inglese" in conti
    imp = client.get("/impostazioni?scheda=importazioni").text
    assert "BB60FM" in imp and "RiBa" in imp and "Fatture elettroniche" in imp
    users = client.get("/impostazioni?scheda=utenti").text
    assert "Giulia Ferri" in users and "(tu)" in users and "Sola lettura" in users
    assert "Cambia la password" in client.get("/impostazioni?scheda=account").text
    assert "Codice fiscale" in client.get("/impostazioni?scheda=boh").text  # → Azienda


def test_cambio_password(client, session, tenant):
    headers = log_in(client, session, tenant)  # anche chi è in sola lettura
    other = TestClient(api.app, follow_redirects=False)
    other.post("/accedi", data={"email": WHO, "password": PASSWORD})
    assert session.scalar(select(func.count()).select_from(WebSession)) == 2
    url = "/impostazioni/password?scheda=account"
    r = client.post(url, data={"attuale": PASSWORD, "nuova": NEW, "ripeti": "diversa-davvero"},
                    headers=headers)  # fmt: skip
    assert toast(r) == ("Password non cambiata: le due password nuove non coincidono", "err")
    r = client.post(url, data={"attuale": PASSWORD, "nuova": "corta", "ripeti": "corta"},
                    headers=headers)  # fmt: skip
    assert "almeno 10 caratteri" in toast(r)[0]
    r = client.post(url, data={"attuale": PASSWORD, "nuova": NEW, "ripeti": NEW},
                    headers=headers)  # fmt: skip
    assert toast(r)[1] == "ok" and "Il mio account" in r.text
    assert auth.authenticate(session, WHO, NEW) is not None
    assert session.scalar(select(func.count()).select_from(WebSession)) == 1  # l'altra è chiusa
    assert client.get("/impostazioni").status_code == 200  # questa resta aperta
    assert session.scalar(select(Event).where(Event.event_type == "password_cambiata"))
    # né le password nuove sbagliate né il cambio riuscito restano come tentativi sbagliati
    assert session.scalar(select(func.count(LoginAttempt.id))) == 0


def test_password_attuale_sbagliata(client, session, tenant):
    headers = log_in(client, session, tenant)
    url = "/impostazioni/password"
    for _ in range(5):
        r = client.post(url, data={"attuale": "sbagliata!!", "nuova": NEW, "ripeti": NEW},
                        headers=headers)  # fmt: skip
        assert toast(r)[0] == "Password non cambiata: la password attuale non è giusta"
    r = client.post(url, data={"attuale": PASSWORD, "nuova": NEW, "ripeti": NEW},
                    headers=headers)  # fmt: skip
    assert "Troppi tentativi" in toast(r)[0]
    assert auth.authenticate(session, WHO, PASSWORD) is not None  # non cambiata
    assert session.scalar(select(func.count()).select_from(Event).where(
        Event.event_type == "password_rifiutata")) == 5  # fmt: skip
    # cinque errori; il tentativo respinto per i troppi errori non allunga l'attesa
    assert session.scalar(select(func.count(LoginAttempt.id))) == 5


def test_senza_codice_csrf(client, session, tenant):
    log_in(client, session, tenant)
    r = client.post("/impostazioni/password", data={"attuale": PASSWORD, "nuova": NEW,
                                                    "ripeti": NEW})  # fmt: skip
    assert r.status_code == 403
