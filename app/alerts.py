"""Avviso all'amministratore quando un servizio systemd non riesce (giornata, backup).

    journalctl -u sollecito-giornata.service -n 80 -o cat | \\
        python -m app.alerts --unita sollecito-giornata.service

Lo lancia `OnFailure=` (deploy/systemd/): le ultime righe del registro arrivano da stdin e
partono per email con il trasporto esistente, quello dell'azienda indicata in
`config/servizio.yaml` (`avvisi.via_azienda`; in sviluppo Mailpit). I log non contengono
dati personali (docs/GDPR.md); email e IBAN si coprono comunque anche qui.
"""

import argparse
import os
import re
import socket
import sys
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

import yaml

from app import clock, logs
from app.config import ConfigError, TenantConfig, load_tenant_config
from app.sending.transport import Sender, SendError, for_tenant, sender_from_env

ROOT = Path(__file__).resolve().parent.parent
LINES = 60  # ultime righe del registro nell'email
ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


class AlertError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    recipient: str
    via: TenantConfig


def settings_path() -> Path:
    return Path(os.environ.get("SOLLECITO_SERVIZIO") or ROOT / "config" / "servizio.yaml")


def settings() -> Settings:
    path = settings_path()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise AlertError(f"{path.name}: non leggibile ({exc})") from exc
    section = raw.get("avvisi") or {}
    recipient = str(section.get("destinatario") or "")
    if not ADDRESS_RE.match(recipient):
        raise AlertError(f"{path.name}: avvisi.destinatario mancante o non valido")
    try:
        via = load_tenant_config(str(section.get("via_azienda") or ""))
    except (ConfigError, FileNotFoundError, KeyError) as exc:
        raise AlertError(f"{path.name}: avvisi.via_azienda non è un'azienda configurata") from exc
    return Settings(recipient, via)


def transport(s: Settings) -> Sender:
    return for_tenant(sender_from_env(), s.via)


def failure_email(unit: str, journal: str, host: str | None = None,
                  s: Settings | None = None) -> EmailMessage:  # fmt: skip
    s = s or settings()
    host = host or socket.gethostname()
    tail = "\n".join(journal.strip().splitlines()[-LINES:])
    email = EmailMessage()
    sender = s.via.messaging.from_address
    email["From"] = formataddr(("Sollecito - avvisi", sender))
    email["To"] = s.recipient
    email["Subject"] = f"Sollecito: {unit} non riuscito su {host}"
    email["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2])
    email.set_content(
        f"Il servizio {unit} è terminato con un errore ({clock.now():%d/%m/%Y %H:%M}, ora di "
        f"Roma).\n\nUltime righe del registro:\n\n{logs.redact(tail)}\n\n"
        f"Il registro completo sulla VM: journalctl -u {unit}\n"
    )
    return email


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Email all'amministratore: servizio fallito")
    parser.add_argument("--unita", required=True, help="nome del servizio systemd")
    args = parser.parse_args(argv)
    logs.setup()
    try:
        s = settings()
        transport(s).send(failure_email(args.unita, sys.stdin.read(), s=s))
    except (AlertError, SendError) as exc:
        print(f"Avviso non inviato: {exc}", file=sys.stderr)
        return 1
    print("Avviso inviato")  # senza l'indirizzo: questo finisce nel registro
    return 0


if __name__ == "__main__":
    sys.exit(main())
