"""Una giornata con un sollecito inviato e una risposta classificata: nei log nessun
indirizzo, nessun IBAN, nessun testo della risposta."""

import io

from app import daily, logs
from app.replies.inbound import ingest_raw
from tests.daily.test_daily import MONDAY, cfg, tools, world  # noqa: F401 (fixture)
from tests.messaging.test_sending import reply
from tests.replies.test_replies_db import FakeClassifier

SENTINEL = "Pagheremo la fattura appena rientra il titolare Gianfranco Bettinelli"


def test_nei_log_della_giornata_nessun_dato_personale(session, cfg, world, tools):  # noqa: F811
    from sqlalchemy import select

    from app.models import Message

    stream = io.StringIO()
    handler = logs.setup(stream=stream, as_json=True)
    try:
        daily.run_tenant(session, cfg, MONDAY, tools)
        sent = session.scalars(select(Message).where(Message.direction == "outbound")).one()
        ingest_raw(session, reply(cfg, sent, SENTINEL, da="mario.verdi@rossi.example"))
        session.commit()
        classifier = FakeClassifier(categoria="promessa_pagamento", riassunto=SENTINEL)
        tools.classifier = lambda c: classifier
        result = daily.run_tenant(session, cfg, MONDAY, tools)
    finally:
        logs.teardown(handler)
    assert classifier.texts and SENTINEL in classifier.texts[0]  # la risposta è passata
    assert dict(next(s for s in result.steps if s.name == "Risposte").counts) == {
        "risposte classificate": 1}  # fmt: skip
    text = stream.getvalue()
    assert '"passo": "Invio"' in text
    for secret in ["rossi.example", "Bettinelli", "Gianfranco", *[a.iban for a in
                                                                  cfg.bank_accounts]]:  # fmt: skip
        assert secret not in text, secret
