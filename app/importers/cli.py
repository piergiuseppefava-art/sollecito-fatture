"""Comandi di importazione.

uv run python -m app.importers.cli tenant lorvani
uv run python -m app.importers.cli fatture --tenant lorvani <file o cartelle>
uv run python -m app.importers.cli anagrafica --tenant lorvani <file>
uv run python -m app.importers.cli estratto-conto --tenant lorvani <file> [--conto KEY]
uv run python -m app.importers.cli dataset --tenant lorvani data/synthetic/seed-42
uv run python -m app.importers.cli report --tenant lorvani [--csv percorso]
"""

import argparse
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import ConfigError, TenantConfig, load_tenant_config, sync_tenant
from app.db import get_session
from app.importers import bank, report
from app.importers.common import FileResult, run_file
from app.importers.customers import handle_customers_csv
from app.importers.invoices import handle_fatturapa, link_pending_credit_notes
from app.importers.invoices_csv import handle_invoices_csv
from app.models import Tenant
from app.models.enums import SourceKind
from app.reconciliation.engine import reconcile
from app.reconciliation.llm import proposer_from_config
from app.scheduling.apply import update_schedule

ROOT = Path(__file__).resolve().parents[2]
INVOICE_SUFFIXES = (".xml", ".p7m")


def invoice_files(paths: list[Path]) -> list[Path]:
    out = []
    for p in paths:
        if p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.suffix.lower() in INVOICE_SUFFIXES)
        else:
            out.append(p)
    return out


def import_invoices(session: Session, cfg: TenantConfig, tenant: Tenant, paths: list[Path]):
    results = []
    for path in invoice_files(paths):
        if path.suffix.lower() == ".csv":
            results.append(
                run_file(session, cfg, tenant, path, SourceKind.INVOICES_CSV, handle_invoices_csv)
            )
        else:
            results.append(
                run_file(session, cfg, tenant, path, SourceKind.FATTURAPA_XML, handle_fatturapa)
            )
    link_pending_credit_notes(session, tenant)
    session.commit()
    return results


def import_customers(session, cfg, tenant, path: Path) -> FileResult:
    return run_file(session, cfg, tenant, path, SourceKind.CUSTOMERS_CSV, handle_customers_csv)


def import_bank(session, cfg, tenant, path: Path, account: str | None = None) -> FileResult:
    return run_file(
        session, cfg, tenant, path, SourceKind.BANK_STATEMENT_CSV, bank.make_handler(account)
    )


def import_dataset(session: Session, cfg: TenantConfig, tenant: Tenant, folder: Path):
    """Ordine: anagrafica, fatture XML, scadenzario del gestionale, estratti conto;
    poi scadenzario e riconciliazione."""
    results = []
    customers = folder / "anagrafica_clienti.csv"
    if customers.exists():
        results.append(import_customers(session, cfg, tenant, customers))
    targets = [folder / "fatture"]
    schedule = folder / "scadenzario_gestionale.csv"
    if schedule.exists():
        targets.append(schedule)
    results += import_invoices(session, cfg, tenant, targets)
    for path in sorted(folder.glob("estratto_conto_*.csv")):
        results.append(import_bank(session, cfg, tenant, path))
    # Scadenze mancanti e note di credito, poi riconciliazione degli incassi
    # (entrambe idempotenti: rilanciate non cambiano nulla).
    update_schedule(session, cfg, tenant)
    reconcile(session, cfg, tenant, llm=proposer_from_config(cfg))
    session.commit()
    return results


def print_results(results: list[FileResult]) -> None:
    by_status = Counter(r.status for r in results)
    totals: Counter = Counter()
    for r in results:
        totals.update(r.counts)
    print("File: " + ", ".join(f"{k} {v}" for k, v in sorted(by_status.items())))
    for k, v in sorted(totals.items()):
        print(f"  {k}: {v}")
    for r in results:
        if r.status == "rifiutato":
            print(f"  RIFIUTATO {r.path.name}: {r.issues[0].message}")


def print_report(session: Session, cfg: TenantConfig, tenant: Tenant, csv_path: Path | None):
    for k, v in report.summary(session, tenant).items():
        print(f"  {k}: {v}")
    lines = report.build_report(session, cfg, tenant)
    print(report.format_report(lines))
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = csv_path or ROOT / "data" / "reports" / f"anomalie_{cfg.slug}_{stamp}.csv"
    report.write_csv(lines, path)
    print(f"\nReport completo: {path}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Importazione dati")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("tenant", help="crea/aggiorna l'azienda dalla configurazione")
    p.add_argument("slug")
    for name in ("fatture", "anagrafica", "estratto-conto", "dataset", "report"):
        p = sub.add_parser(name)
        p.add_argument("--tenant", required=True)
        if name != "report":
            p.add_argument("paths", nargs="+", type=Path)
        if name == "estratto-conto":
            p.add_argument("--conto", default=None, help="chiave del conto in bank_accounts")
        if name == "report":
            p.add_argument("--csv", type=Path, default=None)
    args = parser.parse_args(argv)

    slug = args.slug if args.command == "tenant" else args.tenant
    try:
        cfg = load_tenant_config(slug)
    except ConfigError as exc:
        sys.exit(f"Configurazione: {exc}")
    session = get_session()
    try:
        tenant = sync_tenant(session, cfg)
        session.commit()
        if args.command == "tenant":
            print(f"Azienda {tenant.slug} (id {tenant.id}): {tenant.legal_name}")
        elif args.command == "fatture":
            print_results(import_invoices(session, cfg, tenant, args.paths))
        elif args.command == "anagrafica":
            print_results([import_customers(session, cfg, tenant, p) for p in args.paths])
        elif args.command == "estratto-conto":
            print_results([import_bank(session, cfg, tenant, p, args.conto) for p in args.paths])
        elif args.command == "dataset":
            (folder,) = args.paths
            print_results(import_dataset(session, cfg, tenant, folder))
            print_report(session, cfg, tenant, None)
        elif args.command == "report":
            print_report(session, cfg, tenant, args.csv)
    finally:
        session.close()


if __name__ == "__main__":
    main()
