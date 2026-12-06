"""Crea o aggiorna l'utente del database dell'app (`sollecito_app`) e gli dà i permessi.

    uv run python -m scripts.db.ruolo_app [--genera]

Con `--genera` aggiunge a .env gli URL `..._APP` che mancano (stesso server e database del
proprietario, utente `sollecito_app`, password nuova a caso); senza, li legge da .env.
L'utente si crea con l'amministratore del server PostgreSQL, sulla connessione locale
(`PG_ADMIN_URL` per un'altra); i permessi li dà il proprietario di ogni database (gli URL
senza `_APP`). Si può rilanciare: non duplica nulla. Nessuna password viene stampata.
"""

import argparse
import os
import secrets
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg import sql
from sqlalchemy.engine import make_url

from app.db import APP_ROLE, APP_ROLE_GRANTS

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / ".env"
OWNER_VARS = ("DATABASE_URL", "TEST_DATABASE_URL", "DEMO_DATABASE_URL")


def plain(url: str) -> str:
    """URL per psycopg (senza `+psycopg`)."""
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


def generate_urls() -> list[str]:
    """Aggiunge a .env gli URL `_APP` che mancano, con una sola password nuova."""
    password = secrets.token_urlsafe(24)
    lines = []
    for var in OWNER_VARS:
        owner = os.environ.get(var)
        if owner and not os.environ.get(f"{var}_APP"):
            url = make_url(owner).set(username=APP_ROLE, password=password)
            value = url.render_as_string(hide_password=False)
            lines.append(f"{var}_APP={value}")
            os.environ[f"{var}_APP"] = value
    if lines:
        with ENV_FILE.open("a", encoding="utf-8") as f:
            f.write("\n# Utente dell'app (punto 4 della sicurezza): scripts/db/ruolo_app.py\n")
            f.write("\n".join(lines) + "\n")
    return [line.split("=", 1)[0] for line in lines]


def app_password() -> str:
    passwords = {make_url(os.environ[f"{v}_APP"]).password for v in OWNER_VARS
                 if os.environ.get(f"{v}_APP")}  # fmt: skip
    if not passwords:
        sys.exit("Nessun URL ..._APP in .env: rilancia con --genera")
    if len(passwords) > 1:
        sys.exit("Gli URL ..._APP in .env hanno password diverse: devono essere uguali")
    return passwords.pop()


def create_role(password: str) -> str:
    admin = os.environ.get("PG_ADMIN_URL", "postgresql:///postgres")
    with psycopg.connect(admin, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_ROLE,)).fetchone()
        verb = "ALTER" if exists else "CREATE"
        conn.execute(sql.SQL(
            "{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD {}"
        ).format(sql.SQL(verb), sql.Identifier(APP_ROLE), sql.Literal(password)))  # fmt: skip
    return "aggiornato" if exists else "creato"


def grant(owner_url: str) -> str:
    with psycopg.connect(plain(owner_url), autocommit=True) as conn:
        if conn.execute("SELECT to_regclass('public.events')").fetchone()[0] is None:
            return "database vuoto: i permessi arrivano con la migrazione"
        conn.execute(APP_ROLE_GRANTS)
    return "permessi dati"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--genera", action="store_true", help="aggiunge a .env gli URL _APP")
    args = parser.parse_args(argv)
    load_dotenv(ENV_FILE)
    if args.genera:
        added = generate_urls()
        print(f"Aggiunti a .env: {', '.join(added)}" if added else "URL _APP già presenti")
    print(f"Utente {APP_ROLE}: {create_role(app_password())}")
    for var in OWNER_VARS:
        url = os.environ.get(var)
        if url:
            print(f"  {make_url(url).database}: {grant(url)}")


if __name__ == "__main__":
    main()
