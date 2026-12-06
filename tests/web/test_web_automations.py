"""Interfaccia web, passo 6b: automazioni in sola lettura e interruttore degli invii."""

import json
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.sending.dispatcher import PAUSE_ENV, sending_paused
from web import auth
from web import context as web_context
from web import main as web
from web.views import automations as view

DAY = date(2026, 5, 9)  # sabato: oggi non si invia
PASSWORD = "una-password-lunga"
WHO = "giulia@lorvani.example"


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg):
    return sync_tenant(session, cfg)


@pytest.fixture
def client(session, monkeypatch):
    def test_db():
        yield session

    monkeypatch.setenv("SOLLECITO_OGGI", DAY.isoformat())
    monkeypatch.delenv(PAUSE_ENV, raising=False)
    web.FAILS.clear()
    api.app.dependency_overrides[web_context.db] = test_db
    try:
        yield TestClient(api.app, follow_redirects=False)
    finally:
        api.app.dependency_overrides.clear()


def log_in(client, session, tenant, role) -> dict:
    auth.add_user(session, tenant, WHO, "Giulia Ferri", role, PASSWORD)
    client.post("/accedi", data={"email": WHO, "password": PASSWORD})
    csrf = client.get("/").text.split('"X-CSRF-Token": "')[1].split('"')[0]
    return {"X-CSRF-Token": csrf, "HX-Request": "true"}


def toast(r) -> tuple[str, str]:
    t = json.loads(r.headers["HX-Trigger"])["toast"]
    return t["text"], t["kind"]


def test_pagina_dalla_configurazione(client, session, tenant):
    log_in(client, session, tenant, "viewer")
    html = client.get("/automazioni").text
    assert "Scala dei solleciti" in html and "circa 80 giorni dalla scadenza" in html
    assert "Ufficio amministrazione" in html  # a chi vanno le telefonate (routing.roles)
    assert "lunedì, martedì, mercoledì, giovedì" in html
    assert "dal 8 agosto al 25 agosto" in html
    assert "Non oggi" in html and "festivo o fine settimana" in html
    assert "11/05/2026" in html  # prossimo giorno d'invio: lunedì
    assert "Interruttore degli invii" not in html  # solo per gli amministratori


def test_scala(cfg):
    c = SimpleNamespace(cfg=cfg)  # la scala legge solo la configurazione
    steps = view.ladder(c)
    assert [(s.key, s.total_days, s.kind) for s in steps] == [
        ("sollecito_1", 10, "message"), ("sollecito_2", 25, "message"),
        ("telefonata", 35, "task"), ("messa_in_mora", 50, "message"),
        ("recupero_legale", 80, "task")]  # fmt: skip
    assert steps[3].channel.startswith("PEC") and steps[2].assign_to == "Ufficio amministrazione"


def test_modello_del_testo(client, session, tenant):
    log_in(client, session, tenant, "viewer")
    panel = client.get("/automazioni/modelli/cortese").text
    assert '<mark class="ph" title="nome del cliente">$customer</mark>' in panel
    assert "Ritardi frequenti" in panel and "config/tenants/lorvani/templates/it.yaml" in panel
    en = client.get("/automazioni/modelli/cortese?lingua=en").text
    assert "templates/en.yaml" in en
    assert client.get("/automazioni/modelli/cortese?lingua=xx").status_code == 200  # → it
    assert client.get("/automazioni/modelli/inesistente").status_code == 404


def test_testo_del_modello_senza_html():
    marked = view.highlight("Gentile <b>$customer</b>, ${total}")
    assert "&lt;b&gt;" in marked and 'title="totale dovuto">${total}</mark>' in marked


@pytest.mark.parametrize("role", ["viewer", "operator"])
def test_interruttore_solo_amministratori(client, session, tenant, role):
    headers = log_in(client, session, tenant, role)
    r = client.post("/automazioni/sospendi", data={"motivo": "prova"}, headers=headers)
    assert r.status_code == 403 and sending_paused(session, tenant) is None


def test_sospendi_e_riprendi(client, session, tenant):
    headers = log_in(client, session, tenant, "admin")
    assert "Sospendi gli invii" in client.get("/automazioni").text
    r = client.post("/automazioni/sospendi", data={"motivo": "  "}, headers=headers)
    assert toast(r) == ("Scrivi il motivo della sospensione.", "err")
    assert sending_paused(session, tenant) is None
    r = client.post("/automazioni/sospendi", data={"motivo": "verifica estratti"},
                    headers=headers)  # fmt: skip
    assert toast(r)[1] == "ok" and r.headers["HX-Retarget"] == "#shell"
    event = sending_paused(session, tenant)
    assert (event.actor, event.reason) == (WHO, "verifica estratti")
    assert "Sospesi da giulia@lorvani.example il 09/05/2026: verifica estratti" in r.text
    r = client.post("/automazioni/riprendi", headers=headers)
    assert toast(r)[1] == "ok" and sending_paused(session, tenant) is None
    assert "Sospendi gli invii" in r.text
