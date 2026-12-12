"""Invio delle email: un'interfaccia unica, Mailpit in sviluppo, Amazon SES o Brevo per le
aziende reali.

Ogni azienda sceglie il servizio in `messaging.delivery` e ha il suo account (AWS o Brevo),
con le chiavi nel .env sotto un nome proprio, mai nel file YAML:
- SES: `<account>_ACCESS_KEY_ID`, `<account>_SECRET_ACCESS_KEY` (per esempio
  `SES_LORVANI_ACCESS_KEY_ID`), utente IAM con i soli permessi dell'azienda;
- Brevo: `<account>_SMTP_LOGIN`, `<account>_SMTP_KEY` (per esempio `BREVO_LORVANI_SMTP_KEY`).
Se il servizio sospende l'account di un'azienda (per esempio per troppi reclami), le altre
continuano a inviare con il loro.

SES invia con l'API (SESv2 `SendEmail`, messaggio già costruito da `build_email`): a Milano non
c'è l'invio via SMTP. Niente tracciamento (nessun configuration set con aperture o clic) e
niente link di disiscrizione (mai `ListManagementOptions`). SES sostituisce il Message-ID con il
suo: si salva quello vero, restituito dopo l'invio.

Nessuna email vera per sbaglio. Il servizio reale si usa solo se valgono tutte e tre:
1. il file dell'azienda dice `messaging.delivery.provider: ses` (o `brevo`);
2. il .env di questa macchina dice `SOLLECITO_AMBIENTE=produzione` e `MAIL_TRANSPORT` uguale
   al servizio del file;
3. non si lavora sul database della demo (`SOLLECITO_DB=demo` o un database `*_demo`).
Se ne manca una si usa Mailpit, che accetta solo un server locale. Anche in produzione:
- i domini riservati (`.example`, `.test`, `.invalid`, `.localhost`, example.com...) non
  partono mai: un dato finito per errore in produzione non raggiunge nessuno;
- con le protezioni del primo periodo (`safeguards`) si invia solo agli indirizzi della
  lista ammessa; gli altri messaggi sono fermati e registrati (`RecipientRefused`).
Nei test le chiavi e le variabili d'ambiente dell'invio sono tolte (tests/conftest.py).

Impostazioni in .env (con questi valori predefiniti):
  MAIL_TRANSPORT=mailpit   SMTP_HOST=127.0.0.1   SMTP_PORT=1025

Connessioni sicure verso Brevo e AWS (SMTP e API): certificati verificati con l'elenco di `certifi`,
non con quello del sistema, che su alcune macchine manca (Python di python.org senza
«Install Certificates»): l'invio non dipende da come è configurato il server.
"""

import html
import os
import smtplib
import ssl
from collections.abc import Sequence
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import SMTP as SMTP_POLICY
from email.utils import formataddr, formatdate, getaddresses, make_msgid, parseaddr
from typing import Any, Protocol

import certifi

from app.config import DeliveryConfig, TenantConfig
from app.messaging.pdf import Attachment
from app.models import Message

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
ENVIRONMENT = "SOLLECITO_AMBIENTE"  # produzione: questa macchina può inviare email vere
BREVO_HOST, BREVO_PORT = "smtp-relay.brevo.com", 587
# Domini che non esistono per definizione (RFC 2606 e 6761): mai inviati da un servizio reale.
RESERVED_SUFFIXES = (".example", ".test", ".invalid", ".localhost")
RESERVED_DOMAINS = frozenset({"example.com", "example.net", "example.org", "localhost"})


def tls_context() -> ssl.SSLContext:
    """Contesto TLS per i servizi esterni: autorità di `certifi`, certificato e nome verificati."""
    return ssl.create_default_context(cafile=certifi.where())


class SendError(RuntimeError):
    pass


class RecipientRefused(SendError):
    """Destinatario non ammesso: questo messaggio non parte, gli altri sì."""


@dataclass(frozen=True)
class SendResult:
    message_id: str  # Message-ID dell'email (per collegare le risposte)
    provider_id: str | None = None  # id restituito dal servizio (risposta SMTP di Brevo)


class Sender(Protocol):
    def send(self, email: EmailMessage) -> SendResult: ...


def recipients(email: EmailMessage) -> list[str]:
    fields = [str(v) for key in ("To", "Cc", "Bcc") for v in email.get_all(key, [])]
    return [addr.lower() for _, addr in getaddresses(fields) if addr]


def reserved(address: str) -> bool:
    domain = address.rpartition("@")[2].lower().rstrip(".")
    return domain in RESERVED_DOMAINS or domain.endswith(RESERVED_SUFFIXES)


def refusal(delivery: DeliveryConfig, addresses: list[str]) -> str | None:
    """Perché questi destinatari non si possono raggiungere con il servizio reale."""
    fake = [a for a in addresses if reserved(a)]
    if fake:
        return f"dominio riservato, indirizzo non reale: {', '.join(fake)}"
    if delivery.guarded:
        outside = [a for a in addresses if not delivery.allows(a)]
        if outside:
            return (
                f"fuori dalla lista degli indirizzi ammessi (protezioni del primo periodo): "
                f"{', '.join(outside)}"
            )
    return None


class SmtpSender:
    """SMTP senza autenticazione verso un server locale (Mailpit)."""

    real = False

    def __init__(self, host: str = "127.0.0.1", port: int = 1025, timeout: float = 10.0):
        if host not in LOCAL_HOSTS:
            raise SendError(f"server SMTP {host!r} non locale: in sviluppo si invia solo a Mailpit")
        self.host, self.port, self.timeout = host, port, timeout

    def refusal(self, addresses: list[str]) -> str | None:
        return None  # Mailpit trattiene tutto: nessuna email esce

    def send(self, email: EmailMessage) -> SendResult:
        try:
            with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as smtp:
                smtp.send_message(email)
        except (OSError, smtplib.SMTPException) as exc:
            raise SendError(f"invio non riuscito ({self.host}:{self.port}): {exc}") from exc
        return SendResult(email["Message-ID"])


class BrevoSender:
    """SMTP autenticato (STARTTLS) verso Brevo, con l'account dell'azienda."""

    real = True
    smtp_factory = smtplib.SMTP  # sostituibile nei test: nessuna connessione vera

    def __init__(self, cfg: TenantConfig, login: str, key: str, timeout: float = 30.0):
        self.cfg, self.delivery = cfg, cfg.messaging.delivery
        self.login, self.key, self.timeout = login, key, timeout

    def refusal(self, addresses: list[str]) -> str | None:
        return refusal(self.delivery, addresses)

    def send(self, email: EmailMessage) -> SendResult:
        sender = parseaddr(str(email["From"]))[1].lower()
        if sender != self.cfg.messaging.from_address.lower():
            raise SendError(f"mittente {sender!r} non è quello dell'azienda {self.cfg.slug}")
        to = recipients(email)
        problem = self.refusal(to)
        if problem:
            raise RecipientRefused(problem)
        if not to:
            raise RecipientRefused("nessun destinatario")
        ref = email.get("X-Sollecito-Messaggio")
        if ref and "X-Mailin-Tag" not in email:  # collega gli esiti di consegna al messaggio
            email["X-Mailin-Tag"] = f"sollecito-{ref}"
        data = email.as_bytes(policy=SMTP_POLICY)
        try:
            with self.smtp_factory(BREVO_HOST, BREVO_PORT, timeout=self.timeout) as smtp:
                smtp.starttls(context=tls_context())
                smtp.login(self.login, self.key)
                code, resp = smtp.mail(sender)
                if code != 250:
                    raise smtplib.SMTPSenderRefused(code, resp, sender)
                for address in to:
                    code, resp = smtp.rcpt(address)
                    if code not in (250, 251):
                        raise smtplib.SMTPRecipientsRefused({address: (code, resp)})
                code, resp = smtp.data(data)
                if code != 250:
                    raise smtplib.SMTPDataError(code, resp)
        except (OSError, smtplib.SMTPException) as exc:
            raise SendError(f"invio con Brevo non riuscito ({self.cfg.slug}): {exc}") from exc
        reply = resp.decode(errors="replace") if isinstance(resp, bytes) else str(resp)
        return SendResult(email["Message-ID"], reply.strip()[:255] or None)


def mailpit_sender() -> SmtpSender:
    """Sempre Mailpit: risposte simulate, demo, prove."""
    return SmtpSender(
        os.environ.get("SMTP_HOST", "127.0.0.1"), int(os.environ.get("SMTP_PORT", "1025"))
    )


def real_sending_problem(cfg: TenantConfig) -> str | None:
    """Perché per questa azienda, su questa macchina, si usa Mailpit (None: servizio reale)."""
    if not cfg.messaging.delivery.real:
        return "il file dell'azienda prevede Mailpit"
    if os.environ.get("SOLLECITO_DB", "main") == "demo":
        return "database della demo"
    if os.environ.get(ENVIRONMENT, "") != "produzione":
        return f"{ENVIRONMENT} non è «produzione» in .env"
    transport = os.environ.get("MAIL_TRANSPORT", "mailpit")
    if transport != cfg.messaging.delivery.provider:
        return f"MAIL_TRANSPORT={transport} in .env"
    return None


def credentials(delivery: DeliveryConfig) -> tuple[str, str]:
    login = os.environ.get(f"{delivery.account}_SMTP_LOGIN", "").strip()
    key = os.environ.get(f"{delivery.account}_SMTP_KEY", "").strip()
    if not login or not key:
        raise SendError(
            f"credenziali Brevo mancanti: {delivery.account}_SMTP_LOGIN e "
            f"{delivery.account}_SMTP_KEY in .env"
        )
    return login, key


def ses_credentials(delivery: DeliveryConfig) -> tuple[str, str]:
    key_id = os.environ.get(f"{delivery.account}_ACCESS_KEY_ID", "").strip()
    secret = os.environ.get(f"{delivery.account}_SECRET_ACCESS_KEY", "").strip()
    if not key_id or not secret:
        raise SendError(
            f"credenziali AWS mancanti: {delivery.account}_ACCESS_KEY_ID e "
            f"{delivery.account}_SECRET_ACCESS_KEY in .env"
        )
    return key_id, secret


def aws_client(service: str, region: str, key_id: str, secret: str) -> Any:  # boto3: senza tipi
    """Client AWS con le sole chiavi dell'azienda (mai ~/.aws né variabili AWS_*)."""
    import boto3
    from botocore.config import Config

    session = boto3.session.Session(
        aws_access_key_id=key_id, aws_secret_access_key=secret, region_name=region
    )
    config = Config(connect_timeout=10, read_timeout=30, retries={"mode": "standard"})
    return session.client(service, config=config, verify=certifi.where())


def ses_message_id(ses_id: str, region: str) -> str:
    """Message-ID che SES mette nell'email al posto del nostro (da confermare con l'invio
    reale: in us-east-1 il dominio è email.amazonses.com)."""
    domain = "email.amazonses.com" if region == "us-east-1" else f"{region}.amazonses.com"
    return f"<{ses_id}@{domain}>"


class SesSender:
    """Amazon SES (API SESv2), con l'account AWS e la regione dell'azienda."""

    real = True
    client_factory = staticmethod(aws_client)  # sostituibile nei test: nessuna connessione

    def __init__(self, cfg: TenantConfig, key_id: str, secret: str):
        self.cfg, self.delivery = cfg, cfg.messaging.delivery
        self.client = self.client_factory("sesv2", self.delivery.region, key_id, secret)

    def refusal(self, addresses: list[str]) -> str | None:
        return refusal(self.delivery, addresses)

    def send(self, email: EmailMessage) -> SendResult:
        from botocore.exceptions import BotoCoreError, ClientError

        sender = parseaddr(str(email["From"]))[1].lower()
        if sender != self.cfg.messaging.from_address.lower():
            raise SendError(f"mittente {sender!r} non è quello dell'azienda {self.cfg.slug}")
        to = recipients(email)
        problem = self.refusal(to)
        if problem:
            raise RecipientRefused(problem)
        if not to:
            raise RecipientRefused("nessun destinatario")
        for name in ("List-Unsubscribe", "List-Unsubscribe-Post"):
            if name in email:  # i solleciti non si disdicono con un clic
                raise SendError(f"intestazione {name} non ammessa nei solleciti")
        request: dict[str, Any] = {
            "FromEmailAddress": sender,
            # Busta = destinatari controllati qui sopra, non altri.
            "Destination": {"ToAddresses": to},
            "Content": {"Raw": {"Data": email.as_bytes(policy=SMTP_POLICY)}},
            "ConfigurationSetName": self.delivery.configuration_set,
        }
        ref = email.get("X-Sollecito-Messaggio")
        if ref and str(ref).isdigit():  # collega gli esiti di consegna al messaggio
            request["EmailTags"] = [{"Name": "sollecito", "Value": str(ref)}]
        try:
            response = self.client.send_email(**request)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            text = exc.response.get("Error", {}).get("Message", "")
            if code == "MessageRejected" and "not verified" in text.lower():
                # Sandbox: destinatario non verificato. Questo messaggio no, gli altri sì.
                raise RecipientRefused(f"SES: {text}") from exc
            raise SendError(f"invio con SES non riuscito ({self.cfg.slug}): {code} {text}") from exc
        except BotoCoreError as exc:
            raise SendError(f"invio con SES non riuscito ({self.cfg.slug}): {exc}") from exc
        ses_id = response["MessageId"]
        return SendResult(ses_message_id(ses_id, self.delivery.region), ses_id)


def sender_for(cfg: TenantConfig) -> Sender:
    """Il trasporto dell'azienda: il suo account reale se tutto lo consente, se no Mailpit."""
    if real_sending_problem(cfg):
        return mailpit_sender()
    delivery = cfg.messaging.delivery
    if delivery.provider == "ses":
        return SesSender(cfg, *ses_credentials(delivery))
    return BrevoSender(cfg, *credentials(delivery))


class TenantSenders:
    """Un trasporto per azienda, scelto al momento dalla sua configurazione.

    Si passa dove il codice lavora su più aziende (ricezione e classificazione delle
    risposte, server); chi invia per un'azienda usa `for_tenant(sender, cfg)`.
    """

    def for_tenant(self, cfg: TenantConfig) -> Sender:
        return sender_for(cfg)

    def send(self, email: EmailMessage) -> SendResult:
        raise SendError("trasporto da scegliere per azienda: usare for_tenant(sender, cfg)")


def for_tenant(sender: "Sender | TenantSenders", cfg: TenantConfig) -> Sender:
    """Il trasporto da usare per l'azienda `cfg` (un trasporto fisso resta quello)."""
    if isinstance(sender, TenantSenders):
        return sender.for_tenant(cfg)
    return sender


def sender_from_env() -> TenantSenders:
    """Trasporti di tutte le aziende, scelti da configurazione e .env (vedi in cima)."""
    transport = os.environ.get("MAIL_TRANSPORT", "mailpit")
    if transport not in ("mailpit", "ses", "brevo"):
        raise SendError(f"MAIL_TRANSPORT={transport!r}: mailpit, ses o brevo")
    mailpit_sender()  # Mailpit configurato bene (server locale), usato da chi non è reale
    return TenantSenders()


BODY_STYLE = (
    "margin:0;padding:16px;font-family:Arial,Helvetica,sans-serif;font-size:14px;"
    "line-height:1.5;color:#222222;background-color:#ffffff"
)


def html_document(body: str, title: str | None, lang: str | None) -> str:
    """Documento HTML completo attorno al corpo del messaggio: doctype, codifica, lingua."""
    lang_attr = f' lang="{html.escape(lang)}"' if lang else ""
    return (
        f"<!DOCTYPE html>\n<html{lang_attr}>\n<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title or '')}</title>\n</head>\n"
        f'<body style="{BODY_STYLE}">\n{body}\n</body>\n</html>\n'
    )


def build_email(
    cfg: TenantConfig, msg: Message, attachments: Sequence[Attachment] = ()
) -> EmailMessage:
    """Email MIME dal messaggio in bozza: testo e HTML, allegati, intestazioni."""
    mc = cfg.messaging
    domain = mc.from_address.rpartition("@")[2]
    email = EmailMessage()
    email["From"] = formataddr((mc.from_name, mc.from_address))
    email["To"] = ", ".join(msg.to_addresses)
    if msg.cc_addresses:
        email["Cc"] = ", ".join(msg.cc_addresses)
    email["Reply-To"] = msg.reply_to
    email["Subject"] = msg.subject
    email["Date"] = formatdate(localtime=True)
    email["Message-ID"] = make_msgid(idstring=f"sollecito-{msg.id}", domain=domain)
    email["X-Sollecito-Messaggio"] = str(msg.id)
    email.set_content(msg.body_text)
    if msg.body_html:
        lang = (msg.generation or {}).get("lingua")
        email.add_alternative(html_document(msg.body_html, msg.subject, lang), subtype="html")
    for a in attachments:
        maintype, _, subtype = a.mime.partition("/")
        email.add_attachment(a.content, maintype=maintype, subtype=subtype, filename=a.filename)
    return email
