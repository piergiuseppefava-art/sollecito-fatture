"""Messaggi di un anno simulato: controlli automatici e campione da leggere (Fase 7).

uv run python -m synthetic.review_messages data/synthetic/seed-42 [--tenant lorvani]
    [--importa] [--test-db] [--out data/reports/messaggi]

Fa lavorare il motore dei solleciti giorno per giorno (operatore simulato che approva) e
compone il messaggio di ogni azione; tutto in una transazione annullata alla fine.
Ogni messaggio passa il controllo dei dati (importi, date, fatture, totale e IBAN tutti e
solo quelli calcolati dal codice): se uno fallisce, viene elencato.
Nella cartella di uscita scrive un campione per modello, lingua e tipo di cliente
(testo e HTML) e qualche scheda delle attività, da leggere per giudicare il tono.
"""

import argparse
import json
import shutil
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import load_tenant_config, sync_tenant
from app.db import bind_tenant, get_engine
from app.dunning.engine import simulate
from app.messaging.cli import generate
from app.messaging.compose import Composer, task_sheet
from app.models import Customer, DunningAction, Message, Tenant
from app.models.enums import ActionKind, ActionStatus

SAMPLES_PER_GROUP = 2


def write_samples(session, cfg, tenant, out: Path) -> int:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    rows = session.execute(
        select(DunningAction, Message, Customer.erp_code)
        .join(Message, Message.id == DunningAction.message_id)
        .join(Customer, Customer.id == DunningAction.customer_id)
        .where(DunningAction.tenant_id == tenant.id)
        .order_by(DunningAction.planned_on, DunningAction.id)
    ).all()
    groups: dict[tuple, list] = defaultdict(list)
    for action, msg, code in rows:
        g = msg.generation
        key = (g["modello"], g["lingua"], g["tipo_cliente"], action.repeat)
        groups[key].append((action, msg, code))
    index, written = [], 0
    for key, items in sorted(groups.items()):
        for action, msg, code in items[:SAMPLES_PER_GROUP]:
            name = f"{key[0]}_{key[1]}_{key[2]}{'_parziale' if key[3] else ''}_{action.id}"
            head = [
                f"Azione {action.id} del {action.planned_on} — cliente {code}",
                f"A: {', '.join(msg.to_addresses) or '(nessuno)'}",
                *([f"Cc: {', '.join(msg.cc_addresses)}"] if msg.cc_addresses else []),
                f"Rispondi a: {msg.reply_to}",
                f"Oggetto: {msg.subject}",
                f"Allegati: {', '.join(a['fattura'] for a in msg.attachments) or '-'}",
                "-" * 72,
            ]
            (out / f"{name}.txt").write_text("\n".join(head) + "\n" + msg.body_text, "utf-8")
            (out / f"{name}.html").write_text(
                f"<html><head><meta charset='utf-8'><title>{msg.subject}</title></head>"
                f"<body><pre>{chr(10).join(head)}</pre>{msg.body_html}</body></html>",
                "utf-8",
            )
            index.append(f"{name}.txt")
            written += 1
    tasks = session.scalars(
        select(DunningAction)
        .where(
            DunningAction.tenant_id == tenant.id,
            DunningAction.kind == ActionKind.TASK,
            DunningAction.status == ActionStatus.APPROVED,
        )
        .order_by(DunningAction.id)
    ).all()
    by_level: dict[str, list] = defaultdict(list)
    for t in tasks:
        by_level[t.level].append(t)
    for level, items in sorted(by_level.items()):
        for t in items[:SAMPLES_PER_GROUP]:
            name = f"attivita_{level}_{t.id}.txt"
            (out / name).write_text(task_sheet(session, cfg, tenant, t), "utf-8")
            index.append(name)
            written += 1
    (out / "INDICE.txt").write_text("\n".join(index) + "\n", "utf-8")
    return written


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Messaggi di un anno simulato")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--tenant", default="lorvani")
    parser.add_argument("--importa", action="store_true")
    parser.add_argument("--test-db", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("data/reports/messaggi"))
    args = parser.parse_args(argv)
    manifest = json.loads((args.folder / "manifest.json").read_text(encoding="utf-8"))
    start = date.fromisoformat(manifest["params"]["start"])
    end = date.fromisoformat(manifest["reference_date"])
    cfg = load_tenant_config(args.tenant)

    connection = get_engine(test=args.test_db).connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        if args.importa:
            from app.importers.cli import import_dataset

            tenant = sync_tenant(session, cfg)
            import_dataset(session, cfg, tenant, args.folder)
            session.execute(text("ANALYZE"))
        else:
            tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
            if tenant is None:
                sys.exit(f"Azienda {cfg.slug} non presente: usare --importa")
        bind_tenant(session, tenant.id)

        def analyze(r):
            if r.day.day == 1:
                for table in ("dunning_cases", "dunning_actions", "dunning_action_items", "events"):
                    session.execute(text(f"ANALYZE {table}"))

        simulate(session, cfg, tenant, start, end, progress=analyze)
        composer = Composer(session, cfg, tenant)  # frasi fisse (LLM spento senza chiave)
        done, errors = generate(session, cfg, tenant, composer)
        total = sum(done.values())
        print(f"Messaggi composti: {total}; controllo dei dati fallito: {len(errors)} "
              "(deve essere 0)")  # fmt: skip
        by_template: Counter = Counter()
        for (template, lang, _), n in done.items():
            by_template[(template, lang)] += n
        for (template, lang), n in sorted(by_template.items()):
            print(f"  {template:<18} {lang}  {n}")
        for e in errors:
            print(f"  ERRORE {e}")
        no_recipient = session.scalar(
            select(text("count(*)")).select_from(Message).where(Message.to_addresses == [])
        )
        print(f"Senza destinatario (contatto mancante, da completare): {no_recipient}")
        written = write_samples(session, cfg, tenant, args.out)
        print(f"Campione da leggere: {written} file in {args.out}/ (vedi INDICE.txt)")
    finally:
        session.close()
        outer.rollback()
        connection.close()


if __name__ == "__main__":
    main()
