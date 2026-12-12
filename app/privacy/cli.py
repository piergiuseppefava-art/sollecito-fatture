"""Comandi sui dati personali.

uv run python -m app.privacy.cli anonimizza --tenant lorvani [--al AAAA-MM-GG] [--esegui]

Senza --esegui dice soltanto quanti messaggi anonimizzerebbe. Il periodo di conservazione è
`privacy.messages_retention_months` nel file dell'azienda (docs/GDPR.md).
"""

import argparse
import getpass
import sys
from datetime import date

from sqlalchemy import select

from app import clock
from app.config import ConfigError, load_tenant_config
from app.db import bind_tenant, get_session
from app.models import Tenant
from app.privacy.retention import anonymize, plan


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Dati personali")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("anonimizza", help="anonimizza i messaggi oltre la conservazione")
    p.add_argument("--tenant", required=True)
    p.add_argument("--al", type=date.fromisoformat, default=None, help="data di riferimento")
    p.add_argument("--esegui", action="store_true", help="anonimizza davvero (e salva)")
    p.add_argument("--utente", default=getpass.getuser())
    args = parser.parse_args(argv)
    try:
        cfg = load_tenant_config(args.tenant)
    except ConfigError as exc:
        sys.exit(str(exc))
    on = args.al or clock.today()
    session = get_session()
    try:
        tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
        if tenant is None:
            sys.exit(f"Azienda {cfg.slug} non presente: importare prima i dati")
        bind_tenant(session, tenant.id)
        try:
            result = (anonymize(session, cfg, tenant, on, args.utente) if args.esegui
                      else plan(session, cfg, tenant, on))  # fmt: skip
        except ValueError as exc:
            sys.exit(str(exc))
        verb = "Anonimizzati" if args.esegui else "Da anonimizzare (prova: aggiungere --esegui)"
        print(f"{verb}: {len(result.message_ids)} messaggi di prima del {result.before:%d/%m/%Y}")
        if result.kept_open_cases:
            print(f"Lasciati interi: {result.kept_open_cases} messaggi di pratiche ancora aperte")
        if args.esegui:
            session.commit()
    finally:
        session.close()


if __name__ == "__main__":
    main()
