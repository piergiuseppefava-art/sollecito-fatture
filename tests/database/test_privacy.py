"""Dati personali (sicurezza, punto 6): anonimizzazione dei messaggi oltre la conservazione."""

from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from app.config.loader import ConfigError, load_tenant_config
from app.config.model import PrivacyConfig
from app.models import DunningCase, Event, Message
from app.models.enums import CaseStatus
from app.privacy.retention import anonymize, months_before, plan
from tests.replies import test_replies_db as replies
from tests.replies.test_replies_db import FakeClassifier, classify, receive

cfg, tenant, customer, invoice, sent = (
    replies.cfg, replies.tenant, replies.customer, replies.invoice, replies.sent,
)  # fmt: skip

LATER = date(2029, 1, 1)  # soglia 01/01/2027: dopo i messaggi dei test (con la data vera)


def test_mesi_indietro():
    assert months_before(date(2026, 12, 6), 24) == date(2024, 12, 6)
    assert months_before(date(2026, 3, 31), 1) == date(2026, 2, 28)
    assert months_before(date(2024, 3, 31), 1) == date(2024, 2, 29)
    assert months_before(date(2026, 1, 15), 13) == date(2024, 12, 15)


def test_configurazione():
    assert load_tenant_config("lorvani").privacy.messages_retention_months == 24
    assert load_tenant_config("valbruna").privacy == PrivacyConfig()  # non impostata: mai


def test_senza_periodo_non_si_anonimizza(session, cfg, tenant, sent):
    with pytest.raises(ValueError, match="messages_retention_months"):
        plan(session, replace(cfg, privacy=PrivacyConfig()), tenant, LATER)


def test_periodo_non_valido(monkeypatch):
    from app.config import loader

    with pytest.raises(ConfigError, match="messages_retention_months"):
        loader._privacy({"messages_retention_months": 0})


def test_anonimizza_dopo_la_chiusura_della_pratica(session, cfg, tenant, customer, sent):
    action, outbound = sent
    msg = receive(session, cfg, sent, "Pagheremo il 30 maggio. Mario Rossi, 333 1234567")
    classify(session, cfg, tenant, FakeClassifier(
        categoria="promessa", data_promessa="2026-05-30", nuovo_contatto="mario@rossi.example",
        riassunto="Il cliente promette di pagare."))  # fmt: skip
    assert msg.classification_data["riassunto"]
    before = dict(msg.classification_data)

    # Pratica aperta: i messaggi servono ancora, restano interi.
    p = plan(session, cfg, tenant, LATER)
    assert p.message_ids == [] and p.kept_open_cases == 2
    # Ancora dentro il periodo: niente.
    case = session.get(DunningCase, action.dunning_case_id)
    case.status, case.closed_at, case.outcome = CaseStatus.CLOSED, datetime.now(UTC), "paid"
    assert plan(session, cfg, tenant, date(2026, 12, 1)).message_ids == []

    done = anonymize(session, cfg, tenant, LATER, "giulia")
    assert sorted(done.message_ids) == sorted([outbound.id, msg.id])
    session.refresh(msg)
    assert "Mario Rossi" not in msg.body_text and msg.body_text.startswith("[testo cancellato")
    assert msg.subject == "[oggetto cancellato]" and msg.body_html is None
    assert msg.from_address.startswith("…@") and "mario" not in str(msg.classification_data)
    assert msg.classification_data["categoria"] == "promessa"  # il dato sul credito resta
    assert msg.classification_data["data_promessa"] == before["data_promessa"]
    assert msg.classification_data["fatture"] == before["fatture"]
    assert "riassunto" not in msg.classification_data and msg.anonymized_at is not None
    session.refresh(outbound)
    assert all(a.startswith("…@") for a in outbound.to_addresses)
    assert outbound.reply_to and outbound.customer_id == customer.id  # collegamenti intatti
    [event] = session.scalars(select(Event).where(Event.event_type == "messages_anonymized"))
    assert event.payload == {"messaggi": 2, "prima_del": "2027-01-01"} and event.actor == "giulia"

    # Una seconda passata non rifà nulla e non lascia eventi.
    assert anonymize(session, cfg, tenant, LATER, "giulia").message_ids == []
    assert len(session.scalars(select(Event).where(
        Event.event_type == "messages_anonymized")).all()) == 1  # fmt: skip


def test_messaggio_senza_pratica(session, cfg, tenant, sent):
    msg = receive(session, cfg, sent, "Chi siete?", da="ignoto@altrove.example", no_refs=True)
    assert msg.dunning_case_id is None
    assert msg.id in plan(session, cfg, tenant, LATER).message_ids
    assert session.get(Message, msg.id).anonymized_at is None  # il piano non cambia nulla
