"""Interfaccia web, passo 6d: risposte dei clienti da guardare (scheda dei Solleciti)."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.models import Contact, Event, Message
from app.models.enums import MessageStatus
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
    return {"X-CSRF-Token": csrf, "HX-Request": "true",
            "HX-Current-URL": "http://testserver/solleciti?scheda=risposte"}  # fmt: skip


def toast(r) -> tuple[str, str]:
    t = json.loads(r.headers["HX-Trigger"])["toast"]
    return t["text"], t["kind"]


def reply(session, tenant, customer=None, **kw) -> Message:
    fields = dict(tenant_id=tenant.id, direction="inbound", status=MessageStatus.TO_REVIEW,
                  customer_id=customer.id if customer else None,
                  from_address="anna@cliente.example", subject="Re: sollecito",
                  received_at=datetime(2026, 5, 11, 8, 0, tzinfo=UTC),
                  classification="contestazione", classification_confidence=Decimal("0.9"),
                  classification_data={"riassunto": "Contesta la fattura.",
                                       "azioni": ["solleciti sospesi"]})  # fmt: skip
    msg = Message(**fields | kw)
    session.add(msg)
    session.flush()
    return msg


def test_scheda_e_testo_non_fidato(client, session, make, tenant):
    rossi = make.customer(tenant, legal_name="Rossi Impianti S.r.l.")
    reply(session, tenant, rossi, body_text="<script>alert(1)</script> pagate tutto")
    reply(session, tenant, None, classification="gia_pagato")
    log_in(client, session, tenant)
    # senza solleciti da approvare la pagina si apre sulle risposte
    assert "Contesta la fattura." in client.get("/solleciti").text
    html = client.get("/solleciti?scheda=risposte").text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; pagate tutto" in html
    assert "<script>alert(1)" not in html
    assert "Rossi Impianti S.r.l." in html and "Già fatto dal sistema: solleciti sospesi" in html
    assert "da collegare a un cliente" in html and "Di quale cliente è?" in html
    # contestazione prima di «già pagato»
    assert html.index("Contestazione") < html.index("Già pagato")


def test_gestita_con_nota(client, session, make, tenant):
    rossi = make.customer(tenant, legal_name="Rossi Impianti S.r.l.")
    msg = reply(session, tenant, rossi)
    headers = log_in(client, session, tenant)
    r = client.post(f"/solleciti/risposte/{msg.id}/gestita", data={"nota": "chiamato"},
                    headers=headers)  # fmt: skip
    assert toast(r) == ("Risposta gestita: tolta dalla coda", "ok")
    assert msg.status == MessageStatus.REVIEWED and "Nessuna risposta da guardare" in r.text
    event = session.scalar(select(Event).where(Event.event_type == "reply_reviewed"))
    assert (event.actor, event.reason) == (WHO, "chiamato")


def test_collega_riclassifica_referente(client, session, make, tenant):
    rossi = make.customer(tenant, legal_name="Rossi Impianti S.r.l.")
    msg = reply(session, tenant, None)
    headers = log_in(client, session, tenant)
    r = client.post(f"/solleciti/risposte/{msg.id}/collega", data={"cliente": ""},
                    headers=headers)  # fmt: skip
    assert toast(r) == ("Non fatto: scegli il cliente", "err")
    r = client.post(f"/solleciti/risposte/{msg.id}/collega", data={"cliente": str(rossi.id)},
                    headers=headers)  # fmt: skip
    assert toast(r)[1] == "ok" and msg.customer_id == rossi.id
    assert msg.status == MessageStatus.RECEIVED  # da classificare di nuovo
    msg.status = MessageStatus.TO_REVIEW
    r = client.post(f"/solleciti/risposte/{msg.id}/referente", data={"ruolo": "other"},
                    headers=headers)  # fmt: skip
    contact = session.scalar(select(Contact).where(Contact.customer_id == rossi.id))
    assert toast(r)[1] == "ok" and contact.email == "anna@cliente.example"
    assert contact.role == "other" and msg.contact_id == contact.id
    r = client.post(f"/solleciti/risposte/{msg.id}/riclassifica", headers=headers)
    assert toast(r)[1] == "ok" and msg.status == MessageStatus.RECEIVED


def test_nuovo_contatto(client, session, make, tenant):
    rossi = make.customer(tenant, legal_name="Rossi Impianti S.r.l.")
    data = {"riassunto": "Non segue più i pagamenti.", "nuovo_contatto": "conta@rossi.example"}
    msg = reply(session, tenant, rossi, classification="contatto_errato",
                classification_data=data)  # fmt: skip
    headers = log_in(client, session, tenant)
    assert "Nuovo referente proposto:" in client.get("/solleciti?scheda=risposte").text
    r = client.post(f"/solleciti/risposte/{msg.id}/contatto-conferma", headers=headers)
    assert toast(r) == ("Nuovo referente: conta@rossi.example", "ok")
    contact = session.scalar(select(Contact).where(Contact.email == "conta@rossi.example"))
    assert contact.is_primary and contact.active and msg.status == MessageStatus.REVIEWED


def test_sola_lettura_e_azione_sconosciuta(client, session, make, tenant):
    msg = reply(session, tenant, make.customer(tenant))
    headers = log_in(client, session, tenant, "viewer")
    html = client.get("/solleciti?scheda=risposte").text
    assert "Contesta la fattura." in html and "Gestita</button>" not in html
    assert client.post(f"/solleciti/risposte/{msg.id}/gestita", headers=headers).status_code \
        == 403  # fmt: skip
    # il ruolo si controlla prima di tutto: anche un'azione che non esiste è rifiutata così
    assert client.post(f"/solleciti/risposte/{msg.id}/boh", headers=headers).status_code == 403
    other = sync_tenant(session, load_tenant_config("valbruna"))
    foreign = reply(session, other, None)
    session.execute(auth.delete(auth.WebSession))  # nuovo accesso da operatore
    auth.add_user(session, tenant, "op@lorvani.example", "Op", "operator", PASSWORD)
    client.post("/accedi", data={"email": "op@lorvani.example", "password": PASSWORD})
    csrf = client.get("/").text.split('"X-CSRF-Token": "')[1].split('"')[0]
    headers2 = {"X-CSRF-Token": csrf, "HX-Request": "true"}
    assert client.post(f"/solleciti/risposte/{msg.id}/boh", headers=headers2).status_code == 404
    r = client.post(f"/solleciti/risposte/{foreign.id}/gestita", headers=headers2)
    assert toast(r)[1] == "err" and foreign.status == MessageStatus.TO_REVIEW  # altra azienda
