"""Mittente delle risposte verificato (SPF, DKIM, DMARC) prima degli effetti automatici.

Il `From` si falsifica: in produzione un «abbiamo già pagato» con il `From` di un referente
non ferma i solleciti se il servizio di ricezione non ha verificato il mittente. Contano solo
la prima Authentication-Results con l'identificativo del nostro servizio o i verdetti del
webhook JSON. In sviluppo e nella demo (Mailpit) il controllo non si applica.
"""

from dataclasses import replace
from email import message_from_bytes, policy

import pytest
from fastapi.testclient import TestClient

from app.api import main as api
from app.models import Message
from app.models.enums import HoldReason, MessageStatus
from app.replies import inbound
from app.replies.inbound import ingest_raw
from app.replies.sender_auth import from_email, from_json, parse_header
from tests.messaging.test_sending import reply
from tests.replies import test_replies_db as replies
from tests.replies.test_replies_db import FakeClassifier, classify, holds

cfg, tenant, customer, invoice, sent = (
    replies.cfg, replies.tenant, replies.customer, replies.invoice, replies.sent,
)  # fmt: skip

OURS = "amazonses.com"
REFERENTE = "amm@rossi.example"


def email(*headers: str, sender: str = REFERENTE):
    lines = [f"Authentication-Results: {h}" for h in headers]
    raw = "\r\n".join([*lines, f"From: {sender}", "To: x@risposte.example", "", "testo", ""])
    return message_from_bytes(raw.encode(), policy=policy.default)


# --- lettura dell'intestazione ---------------------------------------------------------------


@pytest.mark.parametrize(("header", "ok"), [
    (f"{OURS}; spf=pass smtp.mailfrom=amm@rossi.example; dmarc=pass header.from=rossi.example",
     True),
    (f"{OURS}; dmarc=fail header.from=rossi.example; dkim=pass header.d=rossi.example", False),
    (f"{OURS}; dkim=pass header.d=rossi.example", True),  # senza DMARC: DKIM allineato
    (f"{OURS}; dkim=pass header.d=mail.rossi.example", True),  # sottodominio: allineato
    (f"{OURS}; dkim=pass header.d=altro.example", False),  # firmato da un altro dominio
    (f"{OURS}; spf=pass smtp.mailfrom=bounce@rossi.example", True),
    (f"{OURS}; spf=pass smtp.mailfrom=bounce@altro.example", False),
    (f"{OURS}; spf=fail smtp.mailfrom=amm@rossi.example; dkim=none", False),
    (f"{OURS} 1; dkim=pass (firma buona) header.d=rossi.example", True),  # versione, commenti
    ("mx.altro.example; dmarc=pass header.from=rossi.example", False),  # non è il nostro
])  # fmt: skip
def test_verdetto_dall_intestazione_del_nostro_servizio(header, ok):
    assert from_email(email(header), REFERENTE, OURS) is ok


def test_conta_solo_la_prima_intestazione():
    """Il mittente può scrivere un'intestazione falsa: sta sotto quella del nostro server."""
    falsa = f"{OURS}; dmarc=pass header.from=rossi.example"
    vera = f"{OURS}; spf=fail smtp.mailfrom=amm@rossi.example; dmarc=fail"
    assert from_email(email(vera, falsa), REFERENTE, OURS) is False


def test_senza_identificativo_del_servizio_nessuna_verifica():
    assert from_email(email(f"{OURS}; dmarc=pass"), REFERENTE, "") is False
    assert from_email(email(), REFERENTE, OURS) is False


def test_lettura_dei_metodi():
    serv, v = parse_header(
        "Mx.Example 1; dkim=pass (ok) header.d=a.example header.s=s1;"
        " dkim=fail header.d=b.example; spf=softfail smtp.mailfrom=x@c.example"
    )
    assert serv == "mx.example"
    assert v.dkim == [("pass", "a.example"), ("fail", "b.example")]
    assert v.spf == [("softfail", "c.example")]


@pytest.mark.parametrize(("data", "ok"), [
    ({"dmarc": "PASS"}, True),  # verdetti di Amazon SES
    ({"dmarc": "FAIL", "dkim": "PASS", "dkim_domain": "rossi.example"}, False),
    ({"dkim": "PASS"}, False),  # senza il dominio firmato l'allineamento non si sa
    ({"dkim": "PASS", "dkim_domain": "rossi.example"}, True),
    ({"spf": "PASS", "spf_domain": "altro.example"}, False),
    ({}, False),
])  # fmt: skip
def test_verdetti_del_webhook_json(data, ok):
    assert from_json(data, REFERENTE) is ok


# --- effetti in produzione ---------------------------------------------------------------


@pytest.fixture
def our_service(monkeypatch, cfg):
    """L'azienda dichiara il suo servizio di ricezione (la configurazione letta da inbound)."""
    mine = replace(cfg, messaging=replace(cfg.messaging, inbound_authserv_id=OURS))
    monkeypatch.setattr(inbound, "_load_configs", lambda: ((mine,), ()))
    return mine


def receive(session, cfg, sent, text, *headers: str) -> Message:
    raw = reply(cfg, sent[1], text)
    extra = "".join(f"Authentication-Results: {h}\r\n" for h in headers).encode()
    r = ingest_raw(session, extra + raw)
    return session.get(Message, r.message_id)


def test_produzione_referente_non_verificato_nessun_effetto(session, cfg, tenant, customer, sent,
                                                           our_service, monkeypatch):  # fmt: skip
    monkeypatch.setenv("SOLLECITO_AMBIENTE", "produzione")
    msg = receive(session, cfg, sent, "Abbiamo già pagato.")
    assert msg.from_address == REFERENTE and msg.sender_authenticated is False
    [r] = classify(session, cfg, tenant, FakeClassifier(categoria="gia_pagato"))
    assert holds(session, customer) == []
    assert r.status == MessageStatus.TO_REVIEW
    assert any("non verificato" in t for t in r.todo)


def test_produzione_referente_verificato_effetti_come_prima(session, cfg, tenant, customer, sent,
                                                            our_service, monkeypatch):  # fmt: skip
    monkeypatch.setenv("SOLLECITO_AMBIENTE", "produzione")
    msg = receive(session, cfg, sent, "Abbiamo già pagato.",
                  f"{OURS}; dmarc=pass header.from=rossi.example")  # fmt: skip
    assert msg.sender_authenticated is True
    classify(session, cfg, tenant, FakeClassifier(categoria="gia_pagato"))
    assert [h.reason for h in holds(session, customer)] == [HoldReason.PAYMENT_CLAIMED]


def test_produzione_intestazione_falsa_non_basta(session, cfg, tenant, customer, sent,
                                                our_service, monkeypatch):  # fmt: skip
    """L'intestazione scritta dal mittente non ha l'identificativo del nostro servizio."""
    monkeypatch.setenv("SOLLECITO_AMBIENTE", "produzione")
    msg = receive(session, cfg, sent, "Contestiamo la fattura.",
                  "mx.rossi.example; dmarc=pass header.from=rossi.example")  # fmt: skip
    assert msg.sender_authenticated is False
    classify(session, cfg, tenant, FakeClassifier(categoria="contestazione"))
    assert holds(session, customer) == []


def test_sviluppo_e_demo_senza_controllo(session, cfg, tenant, customer, sent):
    """Mailpit non verifica nulla: fuori produzione il referente basta, come prima."""
    msg = receive(session, cfg, sent, "Abbiamo già pagato.")
    assert msg.sender_authenticated is False
    classify(session, cfg, tenant, FakeClassifier(categoria="gia_pagato"))
    assert [h.reason for h in holds(session, customer)] == [HoldReason.PAYMENT_CLAIMED]


def test_webhook_json_salva_il_verdetto(session, cfg, tenant, sent):
    api.app.dependency_overrides[api.db] = lambda: session
    api.app.dependency_overrides[api.forwarder] = lambda: None
    api.app.dependency_overrides[api.background_classifier] = lambda: None
    try:
        client = TestClient(api.app)
        _, out = sent
        body = {"from": REFERENTE, "to": [out.reply_to], "subject": "Re: sollecito",
                "text": "Pagato.", "in_reply_to": out.internet_message_id}  # fmt: skip
        first = client.post("/webhooks/inbound", json=body | {"message_id": "a@rossi.example",
                                                              "dmarc": "PASS"})  # fmt: skip
        second = client.post("/webhooks/inbound", json=body | {"message_id": "b@rossi.example",
                                                               "dmarc": "FAIL"})  # fmt: skip
    finally:
        api.app.dependency_overrides.clear()
    verified = [session.get(Message, r.json()["message_id"]).sender_authenticated
                for r in (first, second)]  # fmt: skip
    assert verified == [True, False]
