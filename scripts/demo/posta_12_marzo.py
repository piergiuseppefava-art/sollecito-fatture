"""Demo della Fase 8: una giornata di solleciti inviati a Mailpit e risposte ricevute.

    mailpit                                   # in un altro terminale (o brew services)
    uv run python -m scripts.demo.posta_12_marzo [--giorno 2026-03-12] [--svuota-mailpit]

Lavora SOLO sul database della demo (DEMO_DATABASE_URL, nome *_demo), che rifà da zero:
1. importa il dataset seed-42 (anagrafica, fatture, estratti, riconciliazione);
2. fa lavorare il motore fino al giorno prima: quelle azioni contano come già inviate;
3. il giorno scelto: motore, testi, ricontrollo e invio a Mailpit (http://127.0.0.1:8025);
4. simula 4 risposte di clienti (pagamento già fatto, promessa, contestazione da un
   indirizzo generico, mittente sconosciuto) e le registra leggendo da Mailpit;
5. stampa a quale pratica si è collegata ogni risposta.
Poi i comandi funzionano anche sulla demo: SOLLECITO_DB=demo uv run python -m app.messaging.cli ...
"""

import argparse
import json
import os
import sys
import urllib.request
from datetime import date, timedelta
from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

import app.db  # noqa: F401  (carica .env)
from alembic import command
from app.config import load_tenant_config, sync_tenant
from app.dunning.engine import run_day, simulate
from app.importers.cli import import_dataset
from app.messaging.cli import generate, receive_from_mailpit, simulated_reply
from app.models import DunningAction, DunningCase, Message
from app.models.enums import ActionKind, ActionStatus, MessageDirection, MessageStatus
from app.replies.inbound import mailpit_api
from app.sending.dispatcher import Outbox
from app.sending.transport import SendError, mailpit_sender

ROOT = Path(__file__).resolve().parents[2]
# Dati della demo: di norma il dataset sintetico seed-42; per il video quello con i nomi coperti
# (`synthetic.generate --nomi-coperti`): SOLLECITO_DEMO_DATI=seed-42-coperto.
DATASET = ROOT / "data" / "synthetic" / os.environ.get("SOLLECITO_DEMO_DATI", "seed-42")

REPLIES = [
    ("Buongiorno, il bonifico è partito ieri, dovreste vederlo a breve. Cordiali saluti", True),
    ("Buongiorno, purtroppo abbiamo un problema di liquidità: pagheremo entro fine mese.", True),
    ("Contestiamo la fattura: parte del materiale è arrivato danneggiato. Chi possiamo "
     "contattare in qualità?", False),
]  # fmt: skip


def demo_url() -> str:
    import os

    url = os.environ.get("DEMO_DATABASE_URL")
    if not url:
        sys.exit("DEMO_DATABASE_URL non impostata in .env")
    if not make_url(url).database.endswith("_demo"):
        sys.exit("DEMO_DATABASE_URL deve puntare a un database *_demo (viene rifatto da zero)")
    return url


def reset(url: str) -> None:
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_url"] = url
    command.upgrade(config, "head")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Demo della Fase 8")
    parser.add_argument("--giorno", type=date.fromisoformat, default=date(2026, 3, 12))
    parser.add_argument("--svuota-mailpit", action="store_true",
                        help="cancella i messaggi già presenti nel Mailpit locale")  # fmt: skip
    args = parser.parse_args(argv)
    day = args.giorno
    check_mailpit(args.svuota_mailpit)

    engine, cfg, sender = prepare(day)
    with Session(engine) as session:
        reminders = sent_reminders(session)
        if len(reminders) < len(REPLIES):
            sys.exit("Troppi pochi solleciti inviati per simulare le risposte: cambiare --giorno")
        print("4. Risposte simulate dei clienti")
        expected = {}
        for (body, with_refs), msg in zip(REPLIES, reminders, strict=False):
            reply = simulated_reply(cfg, msg, body, None, no_refs=not with_refs)
            sender.send(reply)
            expected[reply["Message-ID"].strip("<>")] = msg.dunning_case_id
        unknown = simulated_reply(cfg, reminders[0], "Vorrei informazioni sui vostri prodotti.",
                                  "info@sconosciuto.example", no_refs=True)  # fmt: skip
        sender.send(unknown)
        expected[unknown["Message-ID"].strip("<>")] = None
        results = receive_from_mailpit(session, sender)
        session.commit()

        print("5. Risposte registrate")
        for mid, case_id in expected.items():
            msg = session.scalar(
                select(Message).where(
                    Message.direction == MessageDirection.INBOUND,
                    Message.internet_message_id == mid,
                )
            )
            if msg is None:
                print(f"   {mid}: NON registrata")
                continue
            got = msg.dunning_case_id
            ok = "ok" if got == case_id else "DIVERSA dall'atteso"
            print(f"   da {msg.from_address:<45} -> pratica {got or '-'} "
                  f"(attesa {case_id or '-'}): {ok}")  # fmt: skip
        outcomes = {f"{k[0]} ({k[1]})": v for k, v in results.items()}
        print(f"   esiti della lettura da Mailpit: {json.dumps(outcomes, ensure_ascii=False)}")
        cases = session.scalar(select(text("count(*)")).select_from(DunningCase))
        print(f"\nPratiche nel database della demo: {cases}. Apri http://127.0.0.1:8025")


def prepare(day: date):
    """Passi 1-3: database rifatto, dati importati, solleciti fino al giorno, invio del
    giorno a Mailpit. -> (engine, configurazione, sender). Usato anche dalla demo Fase 9."""
    url = demo_url()
    print(f"1. Database della demo rifatto da zero ({make_url(url).database})")
    reset(url)
    engine = create_engine(url)
    cfg = load_tenant_config("lorvani")
    sender = mailpit_sender()  # la demo invia sempre e solo a Mailpit
    with Session(engine) as session:
        tenant = sync_tenant(session, cfg)
        import_dataset(session, cfg, tenant, DATASET)
        session.execute(text("ANALYZE"))
        print(f"2. Motore dal {cfg_start()} al {day - timedelta(days=1)} (già inviati)…")
        simulate(session, cfg, tenant, cfg_start(), day - timedelta(days=1))
        session.execute(
            update(DunningAction)
            .where(DunningAction.status == ActionStatus.APPROVED)
            .values(status=ActionStatus.DONE)
        )
        session.commit()

        print(f"3. Giornata del {day}: motore, testi, invio")
        result = run_day(session, cfg, tenant, day, approver="demo")
        done, errors = generate(session, cfg, tenant)
        if errors:
            sys.exit(f"Testi non generati: {errors}")
        try:
            sent = Outbox(session, cfg, tenant, sender).dispatch(day)
        except SendError as exc:
            sys.exit(f"Invio non riuscito: {exc}")
        session.commit()
        print(f"   azioni proposte: {dict(result.actions)}")
        print(f"   inviati a Mailpit: {dict(sent.sent)}"
              + (f"; non inviati: {dict(sent.superseded)}" if sent.superseded else "")
              + (f"; {sent.not_allowed}" if sent.not_allowed else ""))  # fmt: skip
    return engine, cfg, sender


def check_mailpit(empty: bool) -> None:
    try:
        with urllib.request.urlopen(f"{mailpit_api()}/api/v1/info", timeout=3):
            pass
    except OSError:
        sys.exit("Mailpit non raggiungibile su 127.0.0.1:8025: avviarlo con `mailpit`")
    if empty:
        req = urllib.request.Request(f"{mailpit_api()}/api/v1/messages", method="DELETE")
        urllib.request.urlopen(req, timeout=5)


def sent_reminders(session) -> list[Message]:
    return list(session.scalars(
        select(Message)
        .join(DunningAction, DunningAction.message_id == Message.id)
        .where(Message.status == MessageStatus.SENT, DunningAction.kind == ActionKind.MESSAGE)
        .order_by(Message.id)
    ))  # fmt: skip


def cfg_start() -> date:
    manifest = json.loads((DATASET / "manifest.json").read_text(encoding="utf-8"))
    return date.fromisoformat(manifest["params"]["start"])


if __name__ == "__main__":
    main()
