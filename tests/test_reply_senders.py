"""Risposte da mittenti sconosciuti (lacuna d) e soglia di confidenza 0,85 della specifica.

Gli indirizzi di risposta (`pratica-<id>@...`) si indovinano: una email da chi non è tra i
referenti del cliente non deve poter fermare i solleciti (contestazione, «già pagato»,
promessa, dilazione). Va nella coda manuale senza effetti; decide una persona.
"""

from decimal import Decimal

from sqlalchemy import select

from app.models import Promise
from app.models.enums import HoldReason, MessageStatus
from tests import test_replies_db as replies
from tests.test_replies_db import FakeClassifier, classify, holds, receive

cfg, tenant, customer, invoice, sent = (
    replies.cfg, replies.tenant, replies.customer, replies.invoice, replies.sent,
)  # fmt: skip

STRANGER = "qualcuno@altro.example"


def test_contestazione_da_mittente_sconosciuto_non_blocca(session, cfg, tenant, customer, sent):
    msg = receive(session, cfg, sent, "Non paghiamo, merce difettosa.", da=STRANGER)
    [r] = classify(session, cfg, tenant, FakeClassifier(categoria="contestazione"))
    assert holds(session, customer) == []
    assert r.status == MessageStatus.TO_REVIEW and msg.status == MessageStatus.TO_REVIEW
    assert any("mittente" in t for t in r.todo)


def test_gia_pagato_da_mittente_sconosciuto_non_sospende(session, cfg, tenant, customer, sent):
    receive(session, cfg, sent, "Abbiamo già pagato.", da=STRANGER)
    [r] = classify(session, cfg, tenant, FakeClassifier(categoria="gia_pagato"))
    assert holds(session, customer) == [] and r.status == MessageStatus.TO_REVIEW


def test_promessa_da_mittente_sconosciuto_non_registrata(session, cfg, tenant, customer, sent):
    receive(session, cfg, sent, "Paghiamo venerdì 15.", da=STRANGER)
    clf = FakeClassifier(categoria="promessa", data_promessa="2026-05-15")
    [r] = classify(session, cfg, tenant, clf)
    assert session.scalars(select(Promise)).all() == []
    assert holds(session, customer) == [] and r.status == MessageStatus.TO_REVIEW


def test_contestazione_dal_referente_blocca_come_prima(session, cfg, tenant, customer, sent):
    receive(session, cfg, sent, "Non paghiamo, merce difettosa.")
    classify(session, cfg, tenant, FakeClassifier(categoria="contestazione"))
    assert [h.reason for h in holds(session, customer)] == [HoldReason.DISPUTE]


def test_soglia_di_confidenza_085(session, cfg, tenant, customer, sent):
    """Sotto 0,85 decide sempre una persona (sez. 7 della specifica)."""
    assert cfg.replies.threshold == Decimal("0.85")
    receive(session, cfg, sent, "Il bonifico è partito.")
    [r] = classify(session, cfg, tenant, FakeClassifier(categoria="gia_pagato", confidenza=0.82))
    assert r.status == MessageStatus.TO_REVIEW
    assert HoldReason.PAYMENT_CLAIMED not in [h.reason for h in holds(session, customer)]
