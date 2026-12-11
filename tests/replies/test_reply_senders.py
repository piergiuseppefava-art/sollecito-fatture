"""Risposte da mittenti sconosciuti (lacuna d) e soglia di confidenza 0,85 della specifica.

Gli indirizzi di risposta hanno un codice casuale, ma l'indirizzo può essere inoltrato o
finire in mani sbagliate: una email da chi non è tra i referenti del cliente non deve poter
fermare i solleciti (contestazione, «già pagato», promessa, dilazione). Va nella coda manuale
senza effetti; decide una persona.
"""

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import Contact, Promise
from app.models.enums import HoldReason, MessageStatus
from app.replies.manual import reset_reply
from tests.replies import test_replies_db as replies
from tests.replies.test_replies_db import FakeClassifier, classify, holds, receive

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


# --- dominio del cliente -----------------------------------------------------------------


def test_dominio_del_cliente_collega_e_classifica_senza_effetti(session, cfg, tenant, customer,
                                                               sent):  # fmt: skip
    """Un collega del referente (stesso dominio) scrive a un indirizzo generico: la risposta
    si collega al cliente e si classifica, ma senza effetti automatici."""
    msg = receive(session, cfg, sent, "Non paghiamo, merce difettosa.",
                  da="collega@rossi.example", no_refs=True)  # fmt: skip
    assert msg.customer_id == customer.id
    clf = FakeClassifier(categoria="contestazione")
    [r] = classify(session, cfg, tenant, clf)
    assert clf.texts  # classificata
    assert holds(session, customer) == [] and r.status == MessageStatus.TO_REVIEW
    assert any("referente" in t for t in r.todo)


def test_dominio_pubblico_non_collega(session, cfg, tenant, customer, sent):
    session.add(Contact(tenant_id=tenant.id, customer_id=customer.id, role="other",
                        email="rossi.titolare@gmail.com"))  # fmt: skip
    session.flush()
    msg = receive(session, cfg, sent, "Abbiamo pagato.", da="chiunque@gmail.com", no_refs=True)
    assert msg.customer_id is None


def test_dominio_di_due_clienti_non_collega(session, make, cfg, tenant, customer, sent):
    other = make.customer(tenant, erp_code="C9002", country="IT")
    session.add(Contact(tenant_id=tenant.id, customer_id=other.id, role="administration",
                        email="amm2@rossi.example"))  # fmt: skip
    session.flush()
    msg = receive(session, cfg, sent, "Abbiamo pagato.", da="collega@rossi.example",
                  no_refs=True)  # fmt: skip
    assert msg.customer_id is None


@pytest.mark.parametrize("da", ["x@%", "x@%.example", "x@rossi.exampl_", "x@_ossi.example"])
def test_dominio_con_caratteri_jolly_non_collega(session, cfg, tenant, customer, sent, da):
    """`%` e `_` nel dominio del mittente (testo non fidato) sono lettere, non caratteri
    jolly di LIKE: «x@%» non deve combaciare con tutti i referenti."""
    msg = receive(session, cfg, sent, "Abbiamo pagato.", da=da, no_refs=True)
    assert msg.customer_id is None


def test_aggiungi_come_referente(session, cfg, tenant, customer, sent):
    from app.replies.manual import add_sender_as_contact

    msg = receive(session, cfg, sent, "Non paghiamo, merce difettosa.",
                  da="collega@rossi.example", no_refs=True)  # fmt: skip
    clf = FakeClassifier(categoria="contestazione")
    classify(session, cfg, tenant, clf)
    contact = add_sender_as_contact(session, tenant, msg.id, "Giulia")
    assert (contact.email, contact.role, contact.active) == ("collega@rossi.example", "other", True)
    assert not contact.is_primary  # non diventa destinatario dei solleciti
    reset_reply(session, tenant, msg.id, "Giulia")
    classify(session, cfg, tenant, clf)
    assert [h.reason for h in holds(session, customer)] == [HoldReason.DISPUTE]
