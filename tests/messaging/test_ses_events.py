"""Esiti di consegna da Amazon SES (passo 2 del piano SES): coda SQS e modello CloudFormation.

Gli eventi hanno la forma della documentazione di SES («event publishing»: `eventType`,
`mail`, `delivery`/`bounce`/`complaint`/`deliveryDelay`/`reject`). Nessuna connessione: SQS e
STS sono finti (`FakeSqs`, `FakeSts`), come SES nei test dell'invio.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from botocore.exceptions import ClientError
from sqlalchemy import select

from app.models import Contact, Hold
from app.models.enums import HoldReason, MessageStatus
from app.sending.delivery import (
    BLOCKED,
    COMPLAINT,
    DELIVERED,
    HARD,
    SES_QUEUE_SUFFIX,
    SOFT,
    SqsEvents,
    events_source,
    parse_ses,
    sync_delivery,
)
from app.sending.dispatcher import Outbox
from app.sending.transport import SendError, sender_from_env
from tests.messaging.test_real_sending import FIRST_DAY, setup_tenant
from tests.messaging.test_ses_sending import FakeSes, fake_ses, load_ses, production_ses

__all__ = ["fake_ses"]  # fixture automatica del modulo importato: SES finto
ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "docs/invio-reale/aws/sollecito-ses.yaml"
POLICY = ROOT / "docs/invio-reale/aws/iam-sollecito-prova.json"
NOW = datetime(2026, 5, 11, 15, 0, tzinfo=UTC)
ACCOUNT = "123456789012"
QUEUE_URL = f"https://sqs.eu-south-1.amazonaws.com/{ACCOUNT}/sollecito-lorvani-esiti"
ADDRESS = "amm@rossi-impianti.it"


def ses_event(kind: str, msg=None, email=ADDRESS, ses_id="0102019abc-1-000000",
              when="2026-05-11T10:00:00.000Z", **detail) -> dict:  # fmt: skip
    mail = {"timestamp": "2026-05-11T09:59:58.000Z", "messageId": ses_id,
            "source": "solleciti@lorvani.example", "destination": [email],
            "tags": {"ses:configuration-set": ["sollecito-lorvani"]}}  # fmt: skip
    if msg is not None:
        mail["tags"]["sollecito"] = [str(msg.id)]
    event = {"eventType": kind, "mail": mail}
    if kind == "Delivery":
        event["delivery"] = {"timestamp": when, "recipients": [email],
                             "smtpResponse": "250 2.0.0 OK"}  # fmt: skip
    elif kind == "Bounce":
        recipient = {"emailAddress": email, "action": "failed",
                     "diagnosticCode": "smtp; 550 5.1.1 user unknown"}  # fmt: skip
        event["bounce"] = {"bounceType": detail.get("type", "Permanent"),
                           "bounceSubType": detail.get("subtype", "General"),
                           "timestamp": when, "bouncedRecipients": [recipient]}  # fmt: skip
    elif kind == "Complaint":
        event["complaint"] = {"timestamp": when, "complaintFeedbackType": "abuse",
                              "complainedRecipients": [{"emailAddress": email}]}  # fmt: skip
    elif kind == "DeliveryDelay":
        recipient = {"emailAddress": email, "diagnosticCode": "452 4.2.2"}
        event["deliveryDelay"] = {"timestamp": when, "delayType": "MailboxFull",
                                  "delayedRecipients": [recipient]}  # fmt: skip
    elif kind == "Reject":
        event["reject"] = {"reason": "Bad content"}
    return event


def sns_wrapped(event: dict) -> dict:
    """Notifica SNS senza consegna «raw»: l'evento è una stringa in `Message`."""
    return {"Type": "Notification", "MessageId": "sns-1", "Message": json.dumps(event)}


class FakeSts:
    def __init__(self, *args):
        self.args = args

    def get_caller_identity(self):
        return {"Account": ACCOUNT}


class FakeSqs:
    """Coda SQS finta: i messaggi letti si nascondono; si tolgono solo con delete."""

    clients: list = []
    queue: list[dict] = []

    def __init__(self, service, region, key_id, secret):
        self.region, self.key_id, self.secret = region, key_id, secret
        self.received: list[dict] = []
        self.deleted: list[str] = []
        self.error: Exception | None = None
        FakeSqs.clients.append(self)

    def receive_message(self, **params):
        if self.error:
            raise self.error
        self.received.append(params)
        taken = [m for m in FakeSqs.queue if not m.get("hidden")][: params["MaxNumberOfMessages"]]
        for m in taken:
            m["hidden"] = True
        return {"Messages": [{"Body": m["Body"], "ReceiptHandle": m["ReceiptHandle"]}
                             for m in taken]} if taken else {}  # fmt: skip

    def delete_message_batch(self, QueueUrl, Entries):  # noqa: N803 (nomi dell'API)
        assert QueueUrl == QUEUE_URL
        handles = {e["ReceiptHandle"] for e in Entries}
        self.deleted += sorted(handles)
        FakeSqs.queue = [m for m in FakeSqs.queue if m["ReceiptHandle"] not in handles]
        return {"Successful": [{"Id": e["Id"]} for e in Entries]}


def factory(service, region, key_id, secret):
    return FakeSts() if service == "sts" else FakeSqs(service, region, key_id, secret)


@pytest.fixture(autouse=True)
def fake_sqs(monkeypatch):
    FakeSqs.clients, FakeSqs.queue = [], []
    monkeypatch.setattr(SqsEvents, "client_factory", staticmethod(factory))


def enqueue(*bodies) -> None:
    for body in bodies:
        n = len(FakeSqs.queue) + 1
        text = body if isinstance(body, str) else json.dumps(body)
        FakeSqs.queue.append({"Body": text, "ReceiptHandle": f"h{n}"})


@pytest.fixture
def sent(session, make, tmp_path, monkeypatch):
    """Un sollecito inviato con SES all'unico referente del cliente."""
    cfg = load_ses(tmp_path, safeguards=False, allowlist=[])
    production_ses(monkeypatch, "SES_LORVANI")
    tenant, action, msg = setup_tenant(session, make, cfg, ADDRESS)
    Outbox(session, cfg, tenant, sender_from_env()).dispatch(FIRST_DAY)
    assert msg.status == MessageStatus.SENT and FakeSes.clients
    return cfg, tenant, msg


def sync(session, cfg, tenant):
    return sync_delivery(session, cfg, tenant, FIRST_DAY, now=NOW)


# --- lettura degli eventi ---------------------------------------------------------------


def test_eventi_di_ses():
    kinds = {
        "Delivery": DELIVERED,
        "Bounce": HARD,
        "Complaint": COMPLAINT,
        "DeliveryDelay": SOFT,
        "Reject": BLOCKED,
    }
    for name, kind in kinds.items():
        (ev,) = parse_ses(json.dumps(ses_event(name, email="Amm <AMM@Rossi-Impianti.it>")))
        assert (ev.kind, ev.email, ev.ref) == (kind, ADDRESS, "0102019abc-1-000000")
    (ev,) = parse_ses(json.dumps(ses_event("Bounce")))
    assert ev.at == datetime(2026, 5, 11, 10, 0, tzinfo=UTC)
    assert ev.reason == "Permanent/General: smtp; 550 5.1.1 user unknown"


def test_rimbalzo_transient_di_ses_non_consegnato_senza_toccare_il_referente():
    """SES manda «Transient» quando ha già smesso di ritentare: l'indirizzo esiste."""
    for bounce_type in ("Transient", "Undetermined"):
        (ev,) = parse_ses(json.dumps(ses_event("Bounce", type=bounce_type)))
        assert ev.kind == BLOCKED


def test_tag_del_messaggio_e_notifica_sns_non_raw():
    class Msg:
        id = 42

    (ev,) = parse_ses(json.dumps(sns_wrapped(ses_event("Delivery", Msg))))
    assert ev.tag == "sollecito-42" and ev.kind == DELIVERED


def test_aperture_clic_e_invio_ignorati():
    for kind in ("Open", "Click", "Send", "Subscription", "Rendering Failure"):
        assert parse_ses(json.dumps({"eventType": kind, "mail": {"messageId": "x"}})) == []


def test_avviso_di_prova_di_ses_tolto_senza_effetti():
    """SES lo pubblica (testo, non JSON) quando nasce la destinazione degli esiti."""
    assert parse_ses("Successfully validated SNS topic for Amazon SES event publishing.") == []


@pytest.mark.parametrize("body", ["non json", "{}", '{"eventType": "Bounce", "mail": {}}'])
def test_evento_irriconoscibile(body):
    with pytest.raises(ValueError):
        parse_ses(body)


# --- coda SQS ----------------------------------------------------------------------------


def test_fonte_degli_esiti_per_ses(tmp_path, monkeypatch):
    cfg = load_ses(tmp_path)
    assert events_source(cfg) is None  # su questa macchina: Mailpit
    production_ses(monkeypatch, "SES_LORVANI")
    source = events_source(cfg)
    assert isinstance(source, SqsEvents)
    assert source.queue_name == "sollecito-lorvani" + SES_QUEUE_SUFFIX
    (client,) = FakeSqs.clients
    assert (client.region, client.key_id) == ("eu-south-1", "AKIA-SES_LORVANI")
    assert source.url() == QUEUE_URL
    monkeypatch.delenv("SES_LORVANI_SECRET_ACCESS_KEY")
    with pytest.raises(SendError, match="SES_LORVANI_SECRET_ACCESS_KEY"):
        events_source(cfg)


def test_coda_inesistente(tmp_path, monkeypatch):
    production_ses(monkeypatch, "SES_LORVANI")
    source = events_source(load_ses(tmp_path))
    FakeSqs.clients[0].error = ClientError(
        {"Error": {"Code": "AWS.SimpleQueueService.NonExistentQueue", "Message": "no"}},
        "ReceiveMessage",
    )
    with pytest.raises(SendError, match="sollecito-lorvani-esiti inesistente.*sollecito-ses"):
        source.fetch()


def test_lettura_a_blocchi_fino_a_coda_vuota(tmp_path, monkeypatch):
    production_ses(monkeypatch, "SES_LORVANI")
    source = events_source(load_ses(tmp_path))
    enqueue(*[ses_event("Delivery", email=f"a{n}@rossi-impianti.it") for n in range(23)])
    assert len(source.fetch()) == 23
    received = FakeSqs.clients[0].received
    assert len(received) == 4  # 10 + 10 + 3, poi coda vuota
    assert received[0] == {"QueueUrl": QUEUE_URL, "MaxNumberOfMessages": 10,
                           "WaitTimeSeconds": 1, "VisibilityTimeout": 300}  # fmt: skip
    source.acknowledge()
    assert FakeSqs.queue == []


def test_consegnato_e_tolto_dalla_coda_dopo_il_commit(session, sent):
    cfg, tenant, msg = sent
    enqueue(ses_event("Delivery", msg))
    result = sync(session, cfg, tenant)
    assert result.counts[DELIVERED] == 1 and msg.status == MessageStatus.DELIVERED
    assert len(FakeSqs.queue) == 1  # non ancora: gli effetti non sono salvati
    session.commit()
    assert FakeSqs.queue == [] and FakeSqs.clients[-1].deleted == ["h1"]


def test_annullato_resta_in_coda(session, sent):
    cfg, tenant, msg = sent
    enqueue(ses_event("Delivery", msg))
    sync(session, cfg, tenant)
    session.rollback()
    session.commit()
    assert len(FakeSqs.queue) == 1 and not FakeSqs.clients[-1].deleted


def test_collegato_dall_identificativo_di_ses_senza_tag(session, sent):
    cfg, tenant, msg = sent
    enqueue(ses_event("Delivery", ses_id=msg.provider_message_id))
    assert sync(session, cfg, tenant).counts[DELIVERED] == 1
    assert msg.status == MessageStatus.DELIVERED


def test_messaggio_illeggibile_resta_in_coda(session, sent):
    cfg, tenant, msg = sent
    enqueue("non json", ses_event("Delivery", msg))
    result = sync(session, cfg, tenant)
    session.commit()
    assert result.unreadable == 1 and result.counts[DELIVERED] == 1
    assert [m["ReceiptHandle"] for m in FakeSqs.queue] == ["h1"]


def test_evento_riletto_non_conta_due_volte(session, sent):
    """SQS può consegnare due volte lo stesso messaggio."""
    cfg, tenant, msg = sent
    event = ses_event("Bounce", msg)
    enqueue(event, event)
    result = sync(session, cfg, tenant)
    assert result.counts[HARD] == 1 and result.duplicates == 1


# --- effetti ----------------------------------------------------------------------------


def test_rimbalzo_definitivo_disattiva_il_referente(session, sent):
    cfg, tenant, msg = sent
    enqueue(ses_event("Bounce", msg))
    result = sync(session, cfg, tenant)
    assert msg.status == MessageStatus.BOUNCED and result.deactivated == [ADDRESS]
    contact = session.scalar(select(Contact).where(Contact.email == ADDRESS))
    assert not contact.active


def test_rimbalzo_transient_respinto_ma_referente_attivo(session, sent):
    cfg, tenant, msg = sent
    enqueue(ses_event("Bounce", msg, type="Transient", subtype="MailboxFull"))
    result = sync(session, cfg, tenant)
    assert msg.status == MessageStatus.BOUNCED and result.deactivated == []
    assert session.scalar(select(Contact).where(Contact.email == ADDRESS)).active


def test_ritardo_poi_consegnato(session, sent):
    cfg, tenant, msg = sent
    enqueue(ses_event("DeliveryDelay", msg),
            ses_event("Delivery", msg, when="2026-05-11T12:00:00.000Z"))  # fmt: skip
    result = sync(session, cfg, tenant)
    assert result.counts[SOFT] == 1 and msg.status == MessageStatus.DELIVERED


def test_reclamo_blocca_il_cliente(session, sent):
    cfg, tenant, msg = sent
    enqueue(ses_event("Complaint", msg))
    result = sync(session, cfg, tenant)
    assert result.complaints == [msg.customer_id]
    hold = session.scalar(select(Hold).where(Hold.customer_id == msg.customer_id))
    assert hold.reason == HoldReason.SPAM_COMPLAINT and hold.released_at is None


# --- modello CloudFormation e permessi IAM ----------------------------------------------


class CfnLoader(yaml.SafeLoader):
    """Legge i tag di CloudFormation (!Ref, !Sub, !GetAtt) come {tag: valore}."""


CfnLoader.add_multi_constructor(
    "!", lambda loader, tag, node: {"!" + tag: loader.construct_scalar(node)}
)


def template() -> dict:
    return yaml.load(TEMPLATE.read_text(encoding="utf-8"), Loader=CfnLoader)  # noqa: S506


def test_modello_pubblica_solo_gli_esiti_e_mai_aperture_o_clic():
    resources = template()["Resources"]
    (dest,) = [r for r in resources.values()
               if r["Type"] == "AWS::SES::ConfigurationSetEventDestination"]  # fmt: skip
    events = set(dest["Properties"]["EventDestination"]["MatchingEventTypes"])
    assert events == {"delivery", "bounce", "complaint", "reject", "deliveryDelay"}
    assert dest["Properties"]["ConfigurationSetName"] == {"!Ref": "Nome"}
    (sub,) = [r for r in resources.values() if r["Type"] == "AWS::SNS::Subscription"]
    assert sub["Properties"]["RawMessageDelivery"] is True


def test_modello_e_permessi_usano_la_coda_letta_dal_programma():
    data = template()
    queue = data["Resources"]["EsitiCoda"]["Properties"]
    assert queue["QueueName"] == {"!Sub": "${Nome}" + SES_QUEUE_SUFFIX}
    assert queue["RedrivePolicy"]["maxReceiveCount"] == 5
    name = data["Parameters"]["Nome"]["Default"]
    policy = json.loads(POLICY.read_text(encoding="utf-8"))
    sqs = next(s for s in policy["Statement"] if "sqs:ReceiveMessage" in s["Action"])
    assert f"arn:aws:sqs:eu-south-1:ACCOUNT_ID:{name}{SES_QUEUE_SUFFIX}" in sqs["Resource"]
    assert "sqs:DeleteMessage" in sqs["Action"]  # serve anche a DeleteMessageBatch
