"""Demo della Fase 10: una giornata di lavoro fatta solo dall'interfaccia.

    mailpit                                   # in un altro terminale
    uv run python -m scripts.demo.giornata_12_marzo [--giorno 2026-03-12] [--tieni-mailpit]
    SOLLECITO_DB=demo SOLLECITO_OGGI=2026-03-12 uv run uvicorn app.api.main:app --port 8000

Svuota Mailpit e rifà da zero il database della demo (DEMO_DATABASE_URL, *_demo) fermandosi
al giorno prima:
- anagrafica e fatture del dataset seed-42 (le fatture successive non contano prima della
  loro data: scadenzario, motore e riconciliazione guardano la data di emissione);
- estratti conto SOLO fino al giorno prima, riconciliati;
- motore fino al giorno prima, con le azioni considerate già inviate.
Scrive in data/demo/estratti/ gli estratti conto del giorno, da caricare in Incassi, e crea
l'utente della demo (come `giornata_7_settembre`). Poi, dall'interfaccia: estratto e
riconciliazione, solleciti, approvazioni, invio a Mailpit, risposte («Simula una risposta»
nella dashboard), ricezione e classificazione, code. Demo superata da quella del 7 settembre.
"""

import argparse
import csv
import io
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.config import load_tenant_config, sync_tenant
from app.dunning.engine import simulate
from app.importers.cli import import_bank, import_customers, import_invoices
from app.models import DunningAction, Tenant
from app.models.enums import ActionStatus
from app.receivables.apply import update_schedule
from app.reconciliation.engine import reconcile
from app.reconciliation.llm import proposer_from_config
from scripts.demo.posta_12_marzo import DATASET, ROOT, cfg_start, check_mailpit, demo_url, reset

OUT = ROOT / "data" / "demo" / "estratti"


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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Demo della Fase 10")
    parser.add_argument("--giorno", type=date.fromisoformat, default=date(2026, 3, 12))
    parser.add_argument("--tieni-mailpit", action="store_true",
                        help="non svuotare Mailpit (di norma si svuota: le risposte di una demo "
                        "precedente citano pratiche che non esistono più)")  # fmt: skip
    args = parser.parse_args(argv)
    day = args.giorno
    check_mailpit(empty=not args.tieni_mailpit)
    daily_files = prepare_day(day)
    # qui e non in cima: giornata_7_settembre importa da questo modulo
    from scripts.demo.giornata_7_settembre import ACCESS, ADDRESS, add_demo_user  # noqa: PLC0415

    with Session(create_engine(demo_url())) as session:
        tenant = session.execute(select(Tenant).where(Tenant.slug == "lorvani")).scalar_one()
        email = add_demo_user(session, tenant)
        session.commit()
    print(f"\nPronto. Estratti conto del {day:%d/%m/%Y} da caricare in Incassi:")
    for path, n in daily_files:
        print(f"   {path.relative_to(ROOT)}  ({n} movimenti)")
    print("\nAvvio dell'interfaccia (Mailpit acceso per invio e risposte):")
    print(f"   SOLLECITO_DB=demo SOLLECITO_OGGI={day.isoformat()} "
          "uv run uvicorn app.api.main:app --port 8000")  # fmt: skip
    print(f"   {ADDRESS} come {email} (password in {ACCESS.relative_to(ROOT)})")


if __name__ == "__main__":
    main()
