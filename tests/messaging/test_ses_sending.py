"""Invio reale con Amazon SES (passo 1 del piano SES): configurazione, trasporto, protezioni.

Nessuna connessione: il client SES è finto (`FakeSes`), come il server SMTP di Brevo nei test
dell'invio con Brevo. Nei test le variabili dell'invio e le chiavi SES_/AWS_ sono tolte
(tests/conftest.py): qui si rimettono solo quelle finte.
"""

from datetime import date
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default as default_policy

import pytest
import yaml
from botocore.exceptions import ClientError
from sqlalchemy import select

from app.config import ConfigError, load_tenant_config
from app.models import Message
from app.models.enums import MessageStatus
from app.sending.dispatcher import Outbox
from app.sending.transport import (
    RecipientRefused,
    SendError,
    SesSender,
    SmtpSender,
    aws_client,
    sender_for,
    sender_from_env,
    ses_message_id,
)
from tests.messaging.test_real_sending import CONFIG, FIRST_DAY, setup_tenant


def ses_delivery(**kw) -> dict:
    return {"provider": "ses", "region": "eu-south-1", "configuration_set": "sollecito-lorvani",
            "live_from": date(2026, 5, 1),
            "allowlist": ["@rossi-impianti.it", "giulia@lorvani.it"]} | kw  # fmt: skip


def load_ses(tmp_path, slug="lorvani", **kw):
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    data["messaging"]["delivery"] = ses_delivery(**kw)
    (tmp_path / f"{slug}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_tenant_config(slug, tmp_path)


def production_ses(monkeypatch, *accounts):
    monkeypatch.setenv("SOLLECITO_AMBIENTE", "produzione")
    monkeypatch.setenv("MAIL_TRANSPORT", "ses")
    for account in accounts:
        monkeypatch.setenv(f"{account}_ACCESS_KEY_ID", f"AKIA-{account}")
        monkeypatch.setenv(f"{account}_SECRET_ACCESS_KEY", f"segreto-{account.lower()}")


class FakeSes:
    """Client SESv2 finto: registra le richieste; errori su richiesta."""

    clients: list = []

    def __init__(self, service, region, key_id, secret):
        self.service, self.region, self.key_id, self.secret = service, region, key_id, secret
        self.requests: list[dict] = []
        self.error: Exception | None = None
        FakeSes.clients.append(self)

    def send_email(self, **request):
        if self.error:
            raise self.error
        self.requests.append(request)
        return {"MessageId": f"0102019abc-{len(self.requests)}-000000"}


@pytest.fixture(autouse=True)
def fake_ses(monkeypatch):
    FakeSes.clients = []
    monkeypatch.setattr(SesSender, "client_factory", FakeSes)


def email(cfg, *to, cc=(), ref="42") -> EmailMessage:
    e = EmailMessage()
    e["From"] = f"Lorvani <{cfg.messaging.from_address}>"
    e["To"] = ", ".join(to)
    if cc:
        e["Cc"] = ", ".join(cc)
    e["Subject"] = "Promemoria"
    e["Message-ID"] = "<sollecito-1@lorvani.example>"
    if ref:
        e["X-Sollecito-Messaggio"] = ref
    e.set_content("Testo")
    return e


def rejected(message: str, code: str = "MessageRejected") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "SendEmail")


# --- configurazione ----------------------------------------------------------------------


def test_ses_nel_file_dell_azienda(tmp_path):
    d = load_ses(tmp_path).messaging.delivery
    assert (d.provider, d.account, d.region, d.configuration_set) == (
        "ses", "SES_LORVANI", "eu-south-1", "sollecito-lorvani")  # fmt: skip
    assert d.real and d.guarded


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"region": "us-east-1"}, "regione AWS europea"),
        ({"region": ""}, "regione AWS europea"),
        ({"configuration_set": ""}, "configuration_set"),
        ({"configuration_set": "con spazi"}, "configuration_set"),
        ({"provider": "brevo"}, "solo con provider ses"),
    ],
)
def test_ses_configurazione_sbagliata(tmp_path, kw, match):
    with pytest.raises(ConfigError, match=match):
        load_ses(tmp_path, **kw)


# --- scelta del trasporto ----------------------------------------------------------------


def test_ses_solo_con_tutte_e_tre_le_condizioni(tmp_path, monkeypatch):
    cfg = load_ses(tmp_path)
    assert isinstance(sender_for(cfg), SmtpSender)  # .env senza produzione: Mailpit
    production_ses(monkeypatch, "SES_LORVANI")
    monkeypatch.setenv("MAIL_TRANSPORT", "brevo")  # la macchina dice un altro servizio
    assert isinstance(sender_for(cfg), SmtpSender)
    monkeypatch.setenv("MAIL_TRANSPORT", "ses")
    sender = sender_for(cfg)
    assert isinstance(sender, SesSender)
    (client,) = FakeSes.clients
    assert (client.service, client.region) == ("sesv2", "eu-south-1")
    assert (client.key_id, client.secret) == ("AKIA-SES_LORVANI", "segreto-ses_lorvani")


def test_ses_senza_chiavi_non_parte(tmp_path, monkeypatch):
    cfg = load_ses(tmp_path)
    production_ses(monkeypatch)  # nessuna chiave nel .env
    with pytest.raises(SendError, match="SES_LORVANI_ACCESS_KEY_ID"):
        sender_for(cfg)


def test_ses_ammesso_in_mail_transport(monkeypatch):
    monkeypatch.setenv("MAIL_TRANSPORT", "ses")
    sender_from_env()  # nessun errore


def test_client_aws_con_le_sole_chiavi_dell_azienda(monkeypatch):
    """Un profilo o delle chiavi AWS della macchina non prendono il posto di quelle
    dell'azienda (nessuna connessione: si crea solo il client)."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA-MACCHINA")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "segreto-macchina")
    client = aws_client("sesv2", "eu-south-1", "AKIA-AZIENDA", "segreto-azienda")
    creds = client._request_signer._credentials.get_frozen_credentials()
    assert (creds.access_key, creds.secret_key) == ("AKIA-AZIENDA", "segreto-azienda")
    assert client.meta.region_name == "eu-south-1"
    assert client.meta.endpoint_url == "https://email.eu-south-1.amazonaws.com"


# --- invio --------------------------------------------------------------------------------


def test_invio_con_ses(tmp_path, monkeypatch):
    cfg = load_ses(tmp_path)
    production_ses(monkeypatch, "SES_LORVANI")
    result = sender_for(cfg).send(email(cfg, "amm@rossi-impianti.it", cc=["giulia@lorvani.it"]))
    (request,) = FakeSes.clients[0].requests
    assert request["FromEmailAddress"] == cfg.messaging.from_address.lower()
    assert request["Destination"] == {"ToAddresses": ["amm@rossi-impianti.it",
                                                     "giulia@lorvani.it"]}  # fmt: skip
    assert request["ConfigurationSetName"] == "sollecito-lorvani"
    assert request["EmailTags"] == [{"Name": "sollecito", "Value": "42"}]
    assert "ListManagementOptions" not in request  # mai link di disiscrizione
    raw = BytesParser(policy=default_policy).parsebytes(request["Content"]["Raw"]["Data"])
    assert raw["Subject"] == "Promemoria"
    # SES mette il suo Message-ID: si salva quello, con l'id restituito.
    assert result.message_id == "<0102019abc-1-000000@eu-south-1.amazonses.com>"
    assert result.provider_id == "0102019abc-1-000000"


def test_message_id_di_ses():
    assert ses_message_id("abc", "eu-south-1") == "<abc@eu-south-1.amazonses.com>"
    assert ses_message_id("abc", "us-east-1") == "<abc@email.amazonses.com>"


def test_ses_rifiuta_link_di_disiscrizione(tmp_path, monkeypatch):
    cfg = load_ses(tmp_path)
    production_ses(monkeypatch, "SES_LORVANI")
    e = email(cfg, "amm@rossi-impianti.it")
    e["List-Unsubscribe"] = "<mailto:esci@lorvani.it>"
    with pytest.raises(SendError, match="List-Unsubscribe"):
        sender_for(cfg).send(e)
    assert FakeSes.clients[0].requests == []


def test_ses_protezioni_prima_di_chiamare_aws(tmp_path, monkeypatch):
    cfg = load_ses(tmp_path)
    production_ses(monkeypatch, "SES_LORVANI")
    sender = sender_for(cfg)
    with pytest.raises(RecipientRefused, match="lista"):
        sender.send(email(cfg, "chiunque@altro.it"))
    with pytest.raises(RecipientRefused, match="riservato"):
        sender.send(email(cfg, "amm@rossi.example"))
    bad_from = email(cfg, "amm@rossi-impianti.it")
    bad_from.replace_header("From", "altra@valbruna.it")
    with pytest.raises(SendError, match="mittente"):
        sender.send(bad_from)
    assert FakeSes.clients[0].requests == []


def test_ses_sandbox_destinatario_non_verificato(tmp_path, monkeypatch):
    cfg = load_ses(tmp_path)
    production_ses(monkeypatch, "SES_LORVANI")
    sender = sender_for(cfg)
    sender.client.error = rejected(
        "Email address is not verified. The following identities failed the check in region "
        "EU-SOUTH-1: amm@rossi-impianti.it"
    )
    with pytest.raises(RecipientRefused, match="not verified"):
        sender.send(email(cfg, "amm@rossi-impianti.it"))


@pytest.mark.parametrize("code", ["SendingPausedException", "AccountSuspendedException",
                                  "TooManyRequestsException"])  # fmt: skip
def test_ses_errore_del_servizio(tmp_path, monkeypatch, code):
    cfg = load_ses(tmp_path)
    production_ses(monkeypatch, "SES_LORVANI")
    sender = sender_for(cfg)
    sender.client.error = rejected("fermo", code=code)
    with pytest.raises(SendError, match=code) as exc:
        sender.send(email(cfg, "amm@rossi-impianti.it"))
    assert not isinstance(exc.value, RecipientRefused)


# --- dispatcher: un sollecito vero, costruito e inviato ----------------------------------


def test_sollecito_con_ses_senza_disiscrizione_ne_immagini(session, make, tmp_path, monkeypatch):
    cfg = load_ses(tmp_path)
    production_ses(monkeypatch, "SES_LORVANI")
    tenant, action, msg = setup_tenant(session, make, cfg, "amm@rossi-impianti.it")
    result = Outbox(session, cfg, tenant, sender_from_env()).dispatch(FIRST_DAY)
    assert sum(result.sent.values()) == 1
    (request,) = FakeSes.clients[0].requests
    data = request["Content"]["Raw"]["Data"]
    parsed = BytesParser(policy=default_policy).parsebytes(data)
    assert "List-Unsubscribe" not in parsed and "List-Unsubscribe-Post" not in parsed
    page = parsed.get_body(("html",)).get_content()
    assert "<img" not in page.lower()  # nessuna immagine nostra (né di tracciamento)
    assert parsed.get_body(("plain",)) is not None  # anche la versione di solo testo
    assert request["EmailTags"] == [{"Name": "sollecito", "Value": str(msg.id)}]
    msg = session.scalar(select(Message).where(Message.id == msg.id))
    assert msg.status == MessageStatus.SENT
    assert msg.internet_message_id == "0102019abc-1-000000@eu-south-1.amazonses.com"
    assert msg.provider_message_id == "0102019abc-1-000000"


def test_ogni_azienda_con_le_sue_chiavi_aws(tmp_path, monkeypatch):
    lorvani = load_ses(tmp_path)
    other = load_ses(tmp_path, slug="seconda", configuration_set="sollecito-seconda")
    assert other.messaging.delivery.account == "SES_SECONDA"
    production_ses(monkeypatch, "SES_LORVANI", "SES_SECONDA")
    senders = sender_from_env()
    senders.for_tenant(lorvani)
    senders.for_tenant(other)
    assert [c.key_id for c in FakeSes.clients] == ["AKIA-SES_LORVANI", "AKIA-SES_SECONDA"]
