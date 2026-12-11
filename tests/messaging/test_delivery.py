"""Esiti di consegna dal servizio reale: consegnato, rimbalzi, reclami (scenario T-14).

Gli eventi hanno la forma della risposta di Brevo (`GET /v3/smtp/statistics/events`, dalla
documentazione per sviluppatori): `email`, `date`, `event`, `messageId`, `tag`, `reason`.
Nessuna chiamata vera: il servizio è sostituito da un elenco di eventi.
"""

import io
import json
from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select

from app.dunning.engine import run_day
from app.models import Contact, DunningAction, Event, Hold
from app.models.enums import ActionIssue, HoldReason, MessageStatus
from app.sending.delivery import (
    BrevoEvents,
    apply_events,
    delivery_warnings,
    events_source,
    parse_brevo,
    sync_delivery,
)
from app.sending.dispatcher import Outbox
from app.sending.transport import SendError, sender_from_env
from tests.messaging.test_real_sending import (
    FIRST_DAY,
    FakeSmtp,
    fake_smtp,
    load,
    production,
    setup_tenant,
    verifies_with_certifi,
)

__all__ = ["fake_smtp"]  # fixture automatica del modulo importato: server SMTP finto
NOW = datetime(2026, 5, 11, 15, 0, tzinfo=UTC)


def brevo(event, email, msg=None, when="2026-05-11T10:00:00Z", ref=None, reason=None):
    e = {"event": event, "email": email, "date": when,
         "messageId": ref or "<201798300811.5787683@smtp-relay.mailin.fr>"}  # fmt: skip
    if msg is not None:
        e["tag"] = f"sollecito-{msg.id}"
    if reason:
        e["reason"] = reason
    return e


def events(*items):
    return parse_brevo({"events": list(items)})


@pytest.fixture
def sent(session, make, tmp_path, monkeypatch):
    """Un sollecito inviato con Brevo all'unico referente del cliente."""
    cfg = load(tmp_path, safeguards=False, allowlist=[])
    production(monkeypatch, "BREVO_LORVANI")
    tenant, action, msg = setup_tenant(session, make, cfg, "amm@rossi-impianti.it")
    Outbox(session, cfg, tenant, sender_from_env()).dispatch(FIRST_DAY)
    assert msg.status == MessageStatus.SENT
    return cfg, tenant, action, msg


def apply(session, tenant, *items, now=NOW):
    return apply_events(session, tenant, events(*items), FIRST_DAY, now)


# --- lettura -----------------------------------------------------------------------------


def test_lettura_della_risposta_di_brevo():
    out = events(
        brevo("delivered", "A@x.it"), brevo("hardBounces", "b@x.it", reason="user unknown"),
        brevo("opened", "a@x.it"), brevo("bounces", "b@x.it"), brevo("requests", "a@x.it"),
        brevo("spam", "c@x.it"), brevo("deferred", "d@x.it"),
    )  # fmt: skip
    assert [(e.kind, e.email) for e in out] == [
        ("consegnato", "a@x.it"), ("rimbalzo_definitivo", "b@x.it"), ("reclamo", "c@x.it"),
        ("rimbalzo_temporaneo", "d@x.it"),
    ]  # fmt: skip
    assert out[1].reason == "user unknown" and out[0].at == datetime(2026, 5, 11, 10, tzinfo=UTC)


def test_lettura_a_pagine_con_la_chiave_dell_azienda():
    calls = []

    def opener(request, timeout):
        calls.append(request)
        offset = int(parse_qs(urlparse(request.full_url).query)["offset"][0])
        page = [brevo("delivered", f"a{offset + i}@x.it") for i in range(2 if offset == 0 else 1)]
        return io.BytesIO(json.dumps({"events": page}).encode())

    source = BrevoEvents("chiave-api", opener)
    source.page = 2
    got = source.fetch(date(2026, 5, 1), date(2026, 5, 11))
    assert len(got) == 3 and len(calls) == 2
    q = parse_qs(urlparse(calls[0].full_url).query)
    assert (q["startDate"], q["endDate"], q["sort"]) == (["2026-05-01"], ["2026-05-11"], ["asc"])
    assert calls[0].get_header("Api-key") == "chiave-api"


def test_api_di_brevo_con_i_certificati_di_certifi(monkeypatch):
    from app.sending import delivery

    seen = {}

    def urlopen(request, timeout, context):
        seen["context"] = context
        return io.BytesIO(b'{"events": []}')

    monkeypatch.setattr(delivery.urllib.request, "urlopen", urlopen)
    assert BrevoEvents("chiave-api").fetch(date(2026, 5, 1), date(2026, 5, 11)) == []
    assert verifies_with_certifi(seen["context"])


def test_fonte_degli_esiti(tmp_path, monkeypatch):
    from app.config import load_tenant_config

    assert events_source(load_tenant_config("lorvani")) is None  # Mailpit: niente da leggere
    cfg = load(tmp_path)
    assert events_source(cfg) is None  # non in produzione
    production(monkeypatch, "BREVO_LORVANI")
    with pytest.raises(SendError, match="BREVO_LORVANI_API_KEY"):
        events_source(cfg)
    monkeypatch.setenv("BREVO_LORVANI_API_KEY", "k")
    assert isinstance(events_source(cfg), BrevoEvents)


def test_il_trasporto_mette_il_tag_del_messaggio(sent):
    *_, msg = sent
    assert f"X-Mailin-Tag: sollecito-{msg.id}".encode() in FakeSmtp.connections[-1]["data"]


# --- effetti -----------------------------------------------------------------------------


def test_consegnato(session, sent):
    _, tenant, _, msg = sent
    r = apply(session, tenant, brevo("delivered", "amm@rossi-impianti.it", msg))
    assert msg.status == MessageStatus.DELIVERED and r.counts["consegnato"] == 1
    again = apply(session, tenant, brevo("delivered", "amm@rossi-impianti.it", msg))
    assert again.duplicates == 1 and not again.counts  # rilette: nessun effetto


def test_collegato_dal_message_id_senza_tag(session, sent):
    _, tenant, _, msg = sent
    apply(session, tenant, brevo("delivered", "amm@rossi-impianti.it",
                                 ref=f"<{msg.internet_message_id}>"))  # fmt: skip
    assert msg.status == MessageStatus.DELIVERED


def test_nel_dubbio_nessun_effetto(session, sent):
    """Indirizzo non tra i destinatari, riferimento sconosciuto: l'evento non si collega."""
    _, tenant, _, msg = sent
    r = apply(session, tenant, brevo("hardBounces", "altro@rossi-impianti.it", msg),
              brevo("hardBounces", "amm@rossi-impianti.it", ref="<sconosciuto@x>"))  # fmt: skip
    assert r.unmatched == 2 and msg.status == MessageStatus.SENT
    assert session.scalar(select(Contact.active)) is True


def test_riferimento_con_caratteri_jolly_non_si_collega(session, sent):
    """«%» e «_» nel riferimento dell'evento sono lettere, non caratteri jolly di LIKE."""
    _, tenant, _, msg = sent
    assert msg.provider_message_id
    r = apply(session, tenant, brevo("hardBounces", "amm@rossi-impianti.it", ref="<%%%%%%%%>"),
              brevo("hardBounces", "amm@rossi-impianti.it", ref="<________>"))  # fmt: skip
    assert r.unmatched == 2 and msg.status == MessageStatus.SENT


def test_t14_rimbalzo_dell_unico_referente(session, sent):
    cfg, tenant, action, msg = sent
    r = apply(session, tenant, brevo("hardBounces", "amm@rossi-impianti.it", msg,
                                     reason="550 5.1.1 user unknown"))  # fmt: skip
    assert msg.status == MessageStatus.BOUNCED and r.bounced == [msg.id]
    contact = session.scalar(select(Contact).where(Contact.email == "amm@rossi-impianti.it"))
    assert contact.active is False and r.deactivated == ["amm@rossi-impianti.it"]
    assert r.contact_missing == [msg.customer_id]
    assert session.scalar(select(Event).where(Event.event_type == "contact_missing"))
    # La pratica va avanti solo con una persona: il passo successivo esce con manca_email.
    day = FIRST_DAY
    for _ in range(40):
        day += timedelta(days=1)
        run_day(session, cfg, tenant, day)
        nxt = session.scalars(select(DunningAction).where(DunningAction.id != action.id)).first()
        if nxt:
            break
    assert nxt is not None and ActionIssue.NO_EMAIL in nxt.issues
    assert delivery_warnings(session, tenant, FIRST_DAY).bounced == [msg]


def test_rimbalzo_con_un_altro_referente_valido(session, make, sent):
    _, tenant, _, msg = sent
    session.add(Contact(tenant_id=tenant.id, customer_id=msg.customer_id, role="other",
                        email="titolare@rossi-impianti.it"))  # fmt: skip
    session.flush()
    r = apply(session, tenant, brevo("hardBounces", "amm@rossi-impianti.it", msg))
    assert r.deactivated and r.contact_missing == []


def test_rimbalzo_temporaneo_poi_definitivo_dopo_72_ore(session, sent):
    _, tenant, _, msg = sent
    soft = brevo(
        "softBounces",
        "amm@rossi-impianti.it",
        msg,
        when="2026-05-11T15:00:00Z",
        reason="mailbox full",
    )  # 72 ore contate da qui (NOW)
    r = apply(session, tenant, soft)
    assert r.counts["rimbalzo_temporaneo"] == 1 and msg.status == MessageStatus.SENT
    apply(session, tenant, now=NOW + timedelta(hours=71))
    assert msg.status == MessageStatus.SENT
    r = apply(session, tenant, now=NOW + timedelta(hours=73))
    assert msg.status == MessageStatus.BOUNCED and r.contact_missing == [msg.customer_id]


def test_temporaneo_poi_consegnato_non_scade(session, sent):
    _, tenant, _, msg = sent
    apply(
        session,
        tenant,
        brevo("softBounces", "amm@rossi-impianti.it", msg),
        brevo("delivered", "amm@rossi-impianti.it", msg, when="2026-05-11T12:00:00Z"),
    )
    apply(session, tenant, now=NOW + timedelta(days=5))
    assert msg.status == MessageStatus.DELIVERED


def test_bloccato_dal_servizio_non_disattiva_il_referente(session, sent):
    _, tenant, _, msg = sent
    apply(session, tenant, brevo("blocked", "amm@rossi-impianti.it", msg))
    assert msg.status == MessageStatus.BOUNCED
    assert session.scalar(select(Contact.active)) is True


def test_spam_blocca_il_cliente_fino_a_revoca(session, sent):
    cfg, tenant, _, msg = sent
    r = apply(session, tenant, brevo("spam", "amm@rossi-impianti.it", msg))
    (hold,) = session.scalars(select(Hold)).all()
    assert hold.reason == HoldReason.SPAM_COMPLAINT and hold.expires_on is None
    assert hold.customer_id == msg.customer_id and r.complaints == [msg.customer_id]
    apply(session, tenant, brevo("spam", "amm@rossi-impianti.it", msg, when="2026-05-12T09:00Z"))
    assert session.scalar(select(func.count(Hold.id))) == 1
    assert delivery_warnings(session, tenant, FIRST_DAY).complaints == [hold]
    day = FIRST_DAY
    for _ in range(40):  # nessun altro sollecito finché una persona non sblocca
        day += timedelta(days=1)
        run_day(session, cfg, tenant, day)
    assert session.scalar(select(func.count(DunningAction.id))) == 1


def test_allarme_rimbalzi_oltre_il_5_per_cento(session, sent):
    _, tenant, _, msg = sent
    r = apply(session, tenant, brevo("hardBounces", "amm@rossi-impianti.it", msg))
    assert r.alarms and "1 messaggi su 1" in r.alarms[0]
    apply(session, tenant)
    assert (
        session.scalar(select(func.count(Event.id)).where(Event.event_type == "bounce_rate_alarm"))
        == 1
    )
    assert delivery_warnings(session, tenant, FIRST_DAY).alarms


def test_eventi_di_un_altra_azienda_ignorati(session, make, sent):
    """L'account di un'azienda non tocca i messaggi di un'altra, anche con lo stesso tag."""
    _, tenant, _, msg = sent
    other = make.tenant(slug="altra")
    r = apply_events(session, other, events(brevo("hardBounces", "amm@rossi-impianti.it", msg)),
                     FIRST_DAY, NOW)  # fmt: skip
    assert r.unmatched == 1 and msg.status == MessageStatus.SENT


def test_sincronizzazione_dall_ultima_lettura(session, sent):
    cfg, tenant, _, msg = sent

    class Source:
        def __init__(self):
            self.calls = []

        def fetch(self, start, end):
            self.calls.append((start, end))
            return events(brevo("delivered", "amm@rossi-impianti.it", msg))

    src = Source()
    sync_delivery(session, cfg, tenant, FIRST_DAY, src, NOW)
    sync_delivery(session, cfg, tenant, date(2026, 5, 14), src, NOW)
    assert src.calls == [(date(2026, 5, 1), FIRST_DAY), (date(2026, 5, 9), date(2026, 5, 14))]
    assert msg.status == MessageStatus.DELIVERED
    assert session.scalar(select(func.count(Event.id)).where(
        Event.event_type == "delivery_event")) == 1  # fmt: skip


def test_mailpit_nessun_esito(session, make):
    from app.config import load_tenant_config, sync_tenant

    cfg = load_tenant_config("lorvani")
    assert sync_delivery(session, cfg, sync_tenant(session, cfg), FIRST_DAY) is None
