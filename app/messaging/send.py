"""Invio delle email: un'interfaccia unica, un trasporto SMTP verso Mailpit (sviluppo).

Regola del progetto: in sviluppo nessuna email reale. Il trasporto SMTP accetta solo un
server locale (Mailpit su 127.0.0.1:1025): qualunque altro host è rifiutato. Un servizio
reale (Postmark, Amazon SES) sarà un'altra implementazione di `Sender`, scelta da
configurazione, quando servirà per un'azienda pilota.

Impostazioni in .env (con questi valori predefiniti):
  MAIL_TRANSPORT=mailpit   SMTP_HOST=127.0.0.1   SMTP_PORT=1025
"""

import os
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Protocol

from app.config import TenantConfig
from app.messaging.pdf import Attachment
from app.models import Message

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class SendError(RuntimeError):
    pass


@dataclass(frozen=True)
class SendResult:
    message_id: str  # Message-ID dell'email (per collegare le risposte)
    provider_id: str | None = None  # id restituito dal servizio (Postmark, SES...)


class Sender(Protocol):
    def send(self, email: EmailMessage) -> SendResult: ...


class SmtpSender:
    """SMTP senza autenticazione verso un server locale (Mailpit)."""

    def __init__(self, host: str = "127.0.0.1", port: int = 1025, timeout: float = 10.0):
        if host not in LOCAL_HOSTS:
            raise SendError(f"server SMTP {host!r} non locale: in sviluppo si invia solo a Mailpit")
        self.host, self.port, self.timeout = host, port, timeout

    def send(self, email: EmailMessage) -> SendResult:
        try:
            with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as smtp:
                smtp.send_message(email)
        except (OSError, smtplib.SMTPException) as exc:
            raise SendError(f"invio non riuscito ({self.host}:{self.port}): {exc}") from exc
        return SendResult(email["Message-ID"])


def sender_from_env() -> Sender:
    transport = os.environ.get("MAIL_TRANSPORT", "mailpit")
    if transport != "mailpit":
        raise SendError(f"MAIL_TRANSPORT={transport!r}: in questo prototipo solo mailpit")
    return SmtpSender(
        os.environ.get("SMTP_HOST", "127.0.0.1"), int(os.environ.get("SMTP_PORT", "1025"))
    )


def build_email(
    cfg: TenantConfig, msg: Message, attachments: list[Attachment] = ()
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
        email.add_alternative(f"<html><body>{msg.body_html}</body></html>", subtype="html")
    for a in attachments:
        maintype, _, subtype = a.mime.partition("/")
        email.add_attachment(a.content, maintype=maintype, subtype=subtype, filename=a.filename)
    return email
