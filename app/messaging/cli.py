"""Comandi dei messaggi (testi dei solleciti).

uv run python -m app.messaging.cli genera --tenant lorvani
uv run python -m app.messaging.cli mostra --tenant lorvani AZIONE [--html]

`genera` compone in bozza i messaggi delle azioni in attesa di approvazione o approvate che
non ne hanno ancora uno (le attività hanno una scheda, non un messaggio). `mostra` stampa il
messaggio di un'azione, o la scheda di un'attività.
"""

import argparse
import sys
from collections import Counter

from sqlalchemy import select

from app.ai.opening import opening_from_config
from app.config import ConfigError, load_tenant_config
from app.db import get_session
from app.messaging.compose import ComposeError, Composer, task_sheet
from app.models import DunningAction, Message, Tenant
from app.models.enums import ActionKind, ActionStatus


def pending_actions(session, tenant) -> list[DunningAction]:
    return list(
        session.scalars(
            select(DunningAction)
            .where(
                DunningAction.tenant_id == tenant.id,
                DunningAction.kind != ActionKind.TASK,
                DunningAction.message_id.is_(None),
                DunningAction.status.in_([ActionStatus.PENDING_APPROVAL, ActionStatus.APPROVED]),
            )
            .order_by(DunningAction.planned_on, DunningAction.id)
        )
    )


def generate(session, cfg, tenant, composer: Composer | None = None):
    composer = composer or Composer(session, cfg, tenant, opening=opening_from_config(cfg))
    done: Counter = Counter()
    errors: list[str] = []
    for action in pending_actions(session, tenant):
        try:
            with session.begin_nested():
                msg = composer.compose(action)
        except (ComposeError, ConfigError) as exc:
            errors.append(str(exc))
            continue
        done[(msg.generation["modello"], msg.generation["lingua"], msg.generation["apertura"])] += 1
    return done, errors


def print_message(msg: Message, html: bool) -> None:
    print(f"Da:        {msg.from_address}")
    print(f"A:         {', '.join(msg.to_addresses) or '(nessun destinatario)'}")
    if msg.cc_addresses:
        print(f"Cc:        {', '.join(msg.cc_addresses)}")
    print(f"Rispondi:  {msg.reply_to}")
    print(f"Oggetto:   {msg.subject}")
    if msg.attachments:
        print("Allegati:  " + ", ".join(a["fattura"] for a in msg.attachments))
    print(f"Stato:     {msg.status}  ({msg.channel}, apertura {msg.generation['apertura']})")
    print()
    print(msg.body_html if html else msg.body_text)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Testi dei solleciti")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("genera", "mostra"):
        p = sub.add_parser(name)
        p.add_argument("--tenant", required=True)
        if name == "mostra":
            p.add_argument("azione", type=int)
            p.add_argument("--html", action="store_true")
    args = parser.parse_args(argv)
    try:
        cfg = load_tenant_config(args.tenant)
    except ConfigError as exc:
        sys.exit(f"Configurazione: {exc}")
    session = get_session()
    try:
        tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
        if tenant is None:
            sys.exit(f"Azienda {cfg.slug} non presente: importare prima i dati")
        if args.command == "genera":
            done, errors = generate(session, cfg, tenant)
            session.commit()
            print(f"Messaggi generati: {sum(done.values())}")
            for (template, lang, source), n in sorted(done.items()):
                print(f"  {template:<18} {lang}  apertura {source:<6} {n}")
            if errors:
                print(f"Non generati (controlli falliti): {len(errors)}")
                for e in errors:
                    print(f"  {e}")
            return
        action = session.scalar(
            select(DunningAction).where(
                DunningAction.tenant_id == tenant.id, DunningAction.id == args.azione
            )
        )
        if action is None:
            sys.exit(f"Azione {args.azione} non trovata")
        if action.kind == ActionKind.TASK:
            print(task_sheet(session, cfg, tenant, action))
        elif action.message_id is None:
            sys.exit("Messaggio non ancora generato: usare `genera`")
        else:
            print_message(session.get(Message, action.message_id), args.html)
    except (ComposeError, ConfigError) as exc:
        session.rollback()
        sys.exit(f"Errore: {exc}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
