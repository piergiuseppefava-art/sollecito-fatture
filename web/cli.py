"""Utenti dell'interfaccia web.

uv run python -m web.cli aggiungi --tenant lorvani --email nome@azienda.it --nome "Nome Cognome"
                                  [--ruolo admin|operator|viewer]
uv run python -m web.cli elenco --tenant lorvani
uv run python -m web.cli password EMAIL
uv run python -m web.cli disattiva EMAIL      (chiude anche le sessioni aperte)
uv run python -m web.cli riattiva EMAIL

La password si scrive due volte e non compare a schermo; se il comando non è in un
terminale (es. `echo ... |`), si legge una riga dall'ingresso. Mai come argomento: finirebbe
nella cronologia della shell. Con SOLLECITO_DB=demo lavora sul database della demo.
"""

import argparse
import getpass
import sys

from sqlalchemy import delete, select

from app.db import bind_tenant, get_session
from app.models import Tenant, User, WebSession
from app.models.enums import UserRole
from web import auth


def read_password() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Password: ")
    if getpass.getpass("Ripeti la password: ") != first:
        raise ValueError("le due password non coincidono")
    return first


def find_user(session, email: str) -> User:
    user = session.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None:
        raise ValueError(f"nessun utente {email}")
    return user


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="web.cli", description="Utenti dell'interfaccia web")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("aggiungi")
    p.add_argument("--tenant", required=True)
    p.add_argument("--email", required=True)
    p.add_argument("--nome", required=True)
    p.add_argument("--ruolo", default=UserRole.OPERATOR, choices=[r.value for r in UserRole])
    p = sub.add_parser("elenco")
    p.add_argument("--tenant", required=True)
    for name in ("password", "disattiva", "riattiva"):
        sub.add_parser(name).add_argument("email")
    args = parser.parse_args(argv)

    session = get_session()
    try:
        if args.cmd in ("aggiungi", "elenco"):
            tenant = session.scalar(select(Tenant).where(Tenant.slug == args.tenant))
            if tenant is None:
                raise ValueError(f"azienda {args.tenant} non presente nel database")
            bind_tenant(session, tenant.id)
        if args.cmd == "aggiungi":
            user = auth.add_user(session, tenant, args.email, args.nome, args.ruolo,
                                 read_password())  # fmt: skip
            print(f"Utente {user.email} creato ({auth.ROLE_LABELS[UserRole(user.role)]}).")
        elif args.cmd == "elenco":
            users = session.scalars(
                select(User).where(User.tenant_id == tenant.id).order_by(User.full_name)
            ).all()
            for u in users:
                last = f"{u.last_login_at:%d/%m/%Y %H:%M}" if u.last_login_at else "mai"
                state = "" if u.active else "  (disattivato)"
                print(f"{u.email:<36} {u.full_name:<26} {u.role:<9} ultimo accesso {last}"
                      f"{state}")  # fmt: skip
            if not users:
                print("Nessun utente.")
        elif args.cmd == "password":
            user = find_user(session, args.email)
            user.password_hash = auth.hash_password(read_password())
            session.execute(delete(WebSession).where(WebSession.user_id == user.id))
            print(f"Password di {user.email} cambiata; sessioni aperte chiuse.")
        else:
            user = find_user(session, args.email)
            user.active = args.cmd == "riattiva"
            if not user.active:
                session.execute(delete(WebSession).where(WebSession.user_id == user.id))
            print(f"Utente {user.email} {'riattivato' if user.active else 'disattivato'}.")
        session.commit()
    except ValueError as exc:
        session.rollback()
        sys.exit(f"Errore: {exc}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
