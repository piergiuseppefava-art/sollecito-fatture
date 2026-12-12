"""Tempi degli elenchi dell'interfaccia (fatture, scadenzario, clienti) su un dataset grande.

    uv run python -m synthetic.generate --scala 10          # 22.480 fatture, 400 clienti
    uv run python -m scripts.misure.liste --importa data/synthetic/seed-42-x10
    uv run python -m scripts.misure.liste                   # solo le misure

Solo nel database di test (`TEST_DATABASE_URL`, nome *_test), che `pytest` ricrea da zero:
`--importa` cancella lo schema, importa (riconciliazione compresa), fa girare il motore dei
solleciti al giorno di riferimento, salva e fa `ANALYZE`, come farebbe l'autovacuum in
produzione. Le misure girano come proprietario e come utente dell'app (`sollecito_app`, con
row level security, se `TEST_DATABASE_URL_APP` è impostata): mediana di 5 ripetizioni dopo
una a vuoto. Nessuna chiamata a Claude, nessuna email.
"""

import argparse
import cProfile
import io
import pstats
import statistics
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from starlette.datastructures import QueryParams

from app.config import load_tenant_config, sync_tenant
from app.db import bind_tenant, database_url
from app.models import Customer, Installment, Invoice, Tenant

DAY = date(2026, 10, 31)  # giorno di riferimento del dataset seed-42
REPEAT = 5


def _engine(admin: bool):
    url = database_url(test=True, admin=admin)
    if not (make_url(url).database or "").endswith("_test"):
        raise SystemExit("TEST_DATABASE_URL deve puntare a un database *_test")
    return create_engine(url)


def import_dataset(folder: Path) -> None:
    from alembic.config import Config

    from alembic import command
    from app.dunning.engine import run_day
    from app.importers.cli import import_dataset as do_import

    engine = _engine(admin=True)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.attributes["database_url"] = engine.url.render_as_string(hide_password=False)
    command.upgrade(config, "head")
    cfg = load_tenant_config("lorvani")
    t0 = time.perf_counter()
    with Session(engine) as session:
        tenant = sync_tenant(session, cfg)
        session.commit()
        bind_tenant(session, tenant.id)
        do_import(session, cfg, tenant, folder)
        session.commit()
        print(f"importazione e riconciliazione: {time.perf_counter() - t0:.0f} s")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("ANALYZE"))
    t0 = time.perf_counter()
    with Session(engine) as session:
        tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
        bind_tenant(session, tenant.id)
        run_day(session, cfg, tenant, DAY, approver="misura")
        session.commit()
        print(f"motore dei solleciti al {DAY}: {time.perf_counter() - t0:.0f} s")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("ANALYZE"))
    _grant_app_role(engine)


def _grant_app_role(engine) -> None:
    """Lo schema ricreato perde i permessi dell'utente dell'app: solo sul database di test."""
    from scripts.db.ruolo_app import grant

    print(f"utente dell'app: {grant(engine.url.render_as_string(hide_password=False))}")


def cases() -> list[tuple[str, str, str]]:
    return [
        ("fatture", "prima pagina", ""),
        ("fatture", "Scaduta, per stato, pagina 20", "stato=Scaduta&ordina=stato&pagina=20"),
        ("fatture", "ricerca «rossi», 100 righe", "q=rossi&righe=100"),
        ("scadenzario", "lista, scadute", "vista=lista&scheda=scadute"),
        ("scadenzario", "calendario del mese", ""),
        ("clienti", "prima pagina", ""),
    ]


def measure(session: Session, profile: bool) -> None:
    from app.receivables.aging import installment_lines
    from app.reporting.invoices import invoice_rows
    from web.views import customers, invoices, schedule

    cfg = load_tenant_config("lorvani")
    tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
    bind_tenant(session, tenant.id)
    c = SimpleNamespace(db=session, cfg=cfg, tenant=tenant, day=DAY)
    counts = [session.scalar(select(func.count()).select_from(m)) for m in
              (Invoice, Installment, Customer)]  # fmt: skip
    print(f"  dati: {counts[0]} fatture, {counts[1]} rate, {counts[2]} clienti")
    pages = {"fatture": invoices.list_context, "clienti": customers.list_context,
             "scadenzario": schedule.page_context}  # fmt: skip
    runs = [
        ("installment_lines (tutte)", lambda: installment_lines(session, cfg, tenant.id, DAY)),
        ("installment_lines open_only",
         lambda: installment_lines(session, cfg, tenant.id, DAY, open_only=True)),
        ("invoice_rows", lambda: invoice_rows(session, cfg, tenant.id, DAY)),
    ] + [(f"{page}: {label}", (lambda p=page, q=query: pages[p](c, QueryParams(q))))
         for page, label, query in cases()]  # fmt: skip
    for label, fn in runs:
        fn()  # a vuoto: cache del piano e del calendario
        times = []
        for _ in range(REPEAT):
            t0 = time.perf_counter()
            fn()
            times.append(time.perf_counter() - t0)
        print(f"  {label:45s} {statistics.median(times) * 1000:7.0f} ms")
    if profile:
        prof = cProfile.Profile()
        prof.runcall(invoices.list_context, c, QueryParams(""))
        out = io.StringIO()
        pstats.Stats(prof, stream=out).sort_stats("cumulative").print_stats(25)
        print(out.getvalue())


def _median_ms(fn) -> float:
    fn()
    times = []
    for _ in range(REPEAT):
        t0 = time.perf_counter()
        fn()
        times.append(time.perf_counter() - t0)
    return statistics.median(times) * 1000


def probes(session: Session) -> None:
    """Stime, non codice del servizio: quanto costa la stessa lettura senza oggetti ORM
    (strada a) e un'aggregazione per fattura fatta dal database (limite inferiore della
    strada b: senza scadenza utile, stati, contestazioni e solleciti)."""
    from app.models import Installment, Invoice
    from app.receivables.aging import _allocated_as_of

    cfg = load_tenant_config("lorvani")
    tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
    bind_tenant(session, tenant.id)
    alloc = _allocated_as_of(tenant.id, DAY)
    columns = select(
        Installment.id, Installment.invoice_id, Installment.seq, Installment.due_date,
        Installment.due_date_source, Installment.payment_method, Installment.amount,
        Invoice.customer_id, Invoice.document_type, Invoice.number, Invoice.issue_date,
        alloc.c.allocated, alloc.c.pending,
    ).join(Invoice, (Invoice.tenant_id == Installment.tenant_id)
           & (Invoice.id == Installment.invoice_id)).outerjoin(
        alloc, alloc.c.installment_id == Installment.id).where(
        Installment.tenant_id == tenant.id, Invoice.issue_date <= DAY).order_by(
        Invoice.customer_id, Installment.due_date.asc().nulls_last(), Invoice.number,
        Installment.seq)  # fmt: skip
    print(
        f"  {'sonda a: rate come tuple (solo lettura)':45s} "
        f"{_median_ms(lambda: session.execute(columns).all()):7.0f} ms"
    )
    residual = Installment.amount - func.coalesce(alloc.c.allocated, 0)
    per_invoice = (
        select(Invoice.id.label("id"), Invoice.number, Invoice.issue_date,
               func.sum(Installment.amount).label("total"),
               func.sum(func.greatest(residual, 0)).label("residual"),
               func.min(Installment.due_date).filter(residual > 0).label("due"))
        .join(Installment, (Installment.tenant_id == Invoice.tenant_id)
              & (Installment.invoice_id == Invoice.id))
        .outerjoin(alloc, alloc.c.installment_id == Installment.id)
        .where(Invoice.tenant_id == tenant.id, Invoice.issue_date <= DAY)
        .group_by(Invoice.id).subquery()
    )  # fmt: skip

    def page() -> None:
        session.execute(select(per_invoice).order_by(per_invoice.c.issue_date.desc(),
                                                     per_invoice.c.id.desc())
                        .limit(25).offset(475)).all()  # fmt: skip
        session.execute(select(func.count(), func.sum(per_invoice.c.total),
                               func.sum(per_invoice.c.residual))).one()  # fmt: skip

    print(f"  {'sonda b: per fattura in SQL, pagina e totali':45s} {_median_ms(page):7.0f} ms")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Tempi degli elenchi su un dataset grande")
    parser.add_argument("cartella", type=Path, nargs="?", help="dataset da importare")
    parser.add_argument("--importa", action="store_true", help="ricrea lo schema e importa")
    parser.add_argument("--profilo", action="store_true", help="dove va il tempo (fatture)")
    parser.add_argument("--sonde", action="store_true",
                        help="stime delle due strade (tuple; aggregazione in SQL)")  # fmt: skip
    args = parser.parse_args(argv)
    if args.importa:
        if args.cartella is None:
            parser.error("--importa vuole la cartella del dataset")
        import_dataset(args.cartella)
    owner = _engine(True).url.username
    for who, admin in (("proprietario", True), ("utente dell'app (RLS)", False)):
        engine = _engine(admin)
        if not admin and engine.url.username == owner:
            print("\nTEST_DATABASE_URL_APP non impostata: niente misura con RLS")
            break
        print(f"\n{who}: {engine.url.username}")
        with Session(engine) as session:
            measure(session, args.profilo and admin)
            if args.sonde:
                probes(session)
            session.rollback()


if __name__ == "__main__":
    main()
