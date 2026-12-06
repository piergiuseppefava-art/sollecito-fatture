"""Parti comuni della demo: database `*_demo` rifatto da zero fino al giorno prima, Mailpit.

Le usano `giornata_7_settembre` (preparazione), `prova_7_settembre` (prova a vuoto) e gli
script del video (`scripts/video/`).
"""

import csv
import io
import json
import os
import sys
import urllib.request
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

import app.db  # noqa: F401  (carica .env)
from alembic import command
from app.config import load_tenant_config, sync_tenant
from app.dunning.engine import simulate
from app.importers.cli import import_bank, import_customers, import_invoices
from app.models import DunningAction, Tenant
from app.models.enums import ActionStatus
from app.receivables.apply import update_schedule
from app.reconciliation.engine import reconcile
from app.reconciliation.llm import proposer_from_config
from app.replies.inbound import mailpit_api

ROOT = Path(__file__).resolve().parents[2]
# Dati della demo: di norma il dataset sintetico seed-42; per il video quello con i nomi coperti
# (`synthetic.generate --nomi-coperti`): SOLLECITO_DEMO_DATI=seed-42-coperto.
DATASET = ROOT / "data" / "synthetic" / os.environ.get("SOLLECITO_DEMO_DATI", "seed-42")
OUT = ROOT / "data" / "demo" / "estratti"  # estratti conto del giorno, da caricare in Incassi


def demo_url() -> str:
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


def check_mailpit(empty: bool) -> None:
    try:
        with urllib.request.urlopen(f"{mailpit_api()}/api/v1/info", timeout=3):
            pass
    except OSError:
        sys.exit("Mailpit non raggiungibile su 127.0.0.1:8025: avviarlo con `mailpit`")
    if empty:
        req = urllib.request.Request(f"{mailpit_api()}/api/v1/messages", method="DELETE")
        urllib.request.urlopen(req, timeout=5)


def cfg_start() -> date:
    manifest = json.loads((DATASET / "manifest.json").read_text(encoding="utf-8"))
    return date.fromisoformat(manifest["params"]["start"])


def split_statement(path: Path, cfg, day: date) -> tuple[Path, Path, int, int]:
    """Estratto annuale -> (fino al giorno prima, solo il giorno): stesse righe, stesso formato."""
    fmt = cfg.bank_csv
    raw = path.read_text(encoding=fmt.encoding)
    rows = list(csv.reader(io.StringIO(raw), delimiter=fmt.delimiter))
    header, body = rows[0], rows[1:]
    col = header.index(fmt.columns["booking_date"])
    when = lambda r: datetime.strptime(r[col], fmt.date_format).date()  # noqa: E731
    before = [r for r in body if when(r) < day]
    today = [r for r in body if when(r) == day]
    OUT.mkdir(parents=True, exist_ok=True)
    history = OUT / f"{path.stem}_fino_al_{(day - timedelta(days=1)).isoformat()}.csv"
    daily = OUT / f"{path.stem}_{day.isoformat()}.csv"
    for target, content in ((history, before), (daily, today)):
        buf = io.StringIO()
        csv.writer(buf, delimiter=fmt.delimiter, lineterminator="\n").writerows([header, *content])
        target.write_text(buf.getvalue(), encoding=fmt.encoding)
    return history, daily, len(before), len(today)


def prepare_day(day: date, before_engine: Callable[[Session, Tenant], None] | None = None):
    """Rifà il database della demo fermandosi al giorno prima; restituisce gli estratti del
    giorno (percorso, movimenti). `before_engine` gira dopo la riconciliazione e prima del
    motore (es. un operatore simulato che svuota la coda arretrata)."""
    url = demo_url()
    print(f"1. Database della demo rifatto da zero ({make_url(url).database})")
    reset(url)
    cfg = load_tenant_config("lorvani")
    engine = create_engine(url)
    with Session(engine) as session:
        tenant = sync_tenant(session, cfg)
        print("2. Anagrafica e fatture")
        import_customers(session, cfg, tenant, DATASET / "anagrafica_clienti.csv")
        import_invoices(session, cfg, tenant,
                        [DATASET / "fatture", DATASET / "scadenzario_gestionale.csv"])  # fmt: skip
        print(f"3. Estratti conto fino al {day - timedelta(days=1)}")
        daily_files = []
        for path in sorted(DATASET.glob("estratto_conto_*.csv")):
            history, daily, n_before, n_today = split_statement(path, cfg, day)
            import_bank(session, cfg, tenant, history)
            daily_files.append((daily, n_today))
            print(f"   {path.name}: {n_before} movimenti importati, {n_today} del giorno")
        update_schedule(session, cfg, tenant)
        reconcile(session, cfg, tenant, llm=proposer_from_config(cfg))
        session.commit()
        if before_engine:
            before_engine(session, tenant)
            session.commit()
        session.execute(text("ANALYZE"))
        session.commit()
        print(f"4. Motore dal {cfg_start()} al {day - timedelta(days=1)} (azioni già inviate)…")
        simulate(session, cfg, tenant, cfg_start(), day - timedelta(days=1))
        session.execute(
            update(DunningAction)
            .where(DunningAction.status == ActionStatus.APPROVED)
            .values(status=ActionStatus.DONE)
        )
        session.commit()
    return daily_files
