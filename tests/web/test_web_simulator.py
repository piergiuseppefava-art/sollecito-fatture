"""Interfaccia web, passo 6d: simulatore della demo (risposta finta via Mailpit)."""

import json
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.models import Message
from app.models.enums import MessageStatus
from app.sending.transport import SendError, SendResult
from web import auth
from web import context as web_context
from web import main as web
from web.routes import simulator as route
from web.views.simulator import EXAMPLES, example_text, promise_day

DAY = date(2026, 5, 11)
PASSWORD = "una-password-lunga"
WHO = "giulia@lorvani.example"


class FakeMailpit:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, email):
        if self.fail:
            raise SendError("invio non riuscito (127.0.0.1:1025): rifiutato")
        self.sent.append(email)
        return SendResult(email["Message-ID"])


@pytest.fixture
def tenant(session):
    return sync_tenant(session, load_tenant_config("lorvani"))


@pytest.fixture
def mailpit(monkeypatch):
    box = FakeMailpit()
    monkeypatch.setattr(route, "mailpit_sender", lambda: box)
    return box


@pytest.fixture
def client(session, monkeypatch):
    def test_db():
        yield session

    monkeypatch.setenv("SOLLECITO_OGGI", DAY.isoformat())
    monkeypatch.setenv("SOLLECITO_DB", "demo")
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
def sent(session, make, tenant) -> Message:
    rossi = make.customer(tenant, legal_name="Rossi Impianti S.r.l.")
    msg = Message(tenant_id=tenant.id, customer_id=rossi.id, direction="outbound",
                  status=MessageStatus.SENT, subject="Promemoria fattura 12/2026",
                  to_addresses=["anna@rossi.example"], reply_to="r-1@risposte.lorvani.example",
                  internet_message_id="abc@lorvani.example",
                  sent_at=datetime(2026, 5, 8, 9, 0, tzinfo=UTC))  # fmt: skip
    session.add(msg)
    session.flush()
    return msg


def test_testi_di_esempio():
    assert promise_day(date(2026, 5, 11)) == date(2026, 5, 22)  # venerdì dopo una settimana
    text = example_text(EXAMPLES["Promessa"], ["1/2026", "2/2026"], date(2026, 5, 11))
    assert "le fatture 1/2026 e 2/2026" in text and "venerdì 22 maggio" in text


def test_riquadro_e_pannello(client, session, tenant, sent):
    log_in(client, session, tenant)
    assert "Simula una risposta" in client.get("/").text
    html = client.get("/demo/simulatore?esempio=Contestazione").text
    assert "Rossi Impianti S.r.l. — Promemoria fattura 12/2026" in html
    assert "metà del materiale è arrivato danneggiato" in html


def test_invio_a_mailpit(client, session, tenant, sent, mailpit):
    headers = log_in(client, session, tenant)
    r = client.post("/demo/simulatore", data={"messaggio": str(sent.id), "testo": "Pagato ieri"},
                    headers=headers)  # fmt: skip
    assert r.status_code == 204 and toast(r)[1] == "ok"
    assert "drawer-close" in json.loads(r.headers["HX-Trigger"])
    (email,) = mailpit.sent
    assert email["From"] == "anna@rossi.example" and email["To"] == sent.reply_to
    assert email["In-Reply-To"] == "<abc@lorvani.example>"
    # mittente diverso: niente riferimenti, all'indirizzo generale
    client.post("/demo/simulatore", data={"messaggio": str(sent.id), "testo": "Ciao",
                "mittente": "conta@rossi.example"}, headers=headers)  # fmt: skip
    assert mailpit.sent[1]["In-Reply-To"] is None
    assert mailpit.sent[1]["From"] == "conta@rossi.example"


def test_errori(client, session, tenant, sent, mailpit):
    headers = log_in(client, session, tenant)
    post = lambda **d: client.post("/demo/simulatore", data=d, headers=headers)  # noqa: E731
    assert toast(post(messaggio="999999", testo="x")) == ("Scegli un'email inviata", "err")
    assert toast(post(messaggio=str(sent.id), testo=" "))[1] == "err"
    assert toast(post(messaggio=str(sent.id), testo="x", mittente="a@b\r\nBcc: c@d"))[1] == "err"
    mailpit.fail = True
    assert toast(post(messaggio=str(sent.id), testo="x"))[0].startswith("Mailpit non raggiungibile")
    assert mailpit.sent == []


def test_solo_demo_e_solo_chi_agisce(client, session, tenant, sent, mailpit, monkeypatch):
    headers = log_in(client, session, tenant, "viewer")
    assert "Simula una risposta" not in client.get("/").text
    r = client.post("/demo/simulatore", data={"messaggio": str(sent.id), "testo": "x"},
                    headers=headers)  # fmt: skip
    assert r.status_code == 403
    monkeypatch.setenv("SOLLECITO_DB", "main")
    assert client.get("/demo/simulatore").status_code == 404
    assert "Simula una risposta" not in client.get("/").text
