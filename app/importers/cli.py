"""Comandi di importazione.

uv run python -m app.importers.cli tenant lorvani
uv run python -m app.importers.cli fatture --tenant lorvani <file o cartelle>
uv run python -m app.importers.cli anagrafica --tenant lorvani <file>
uv run python -m app.importers.cli estratto-conto --tenant lorvani <file> [--conto KEY] [--al DATA]
uv run python -m app.importers.cli sblocca-estratto --tenant lorvani BLOCCO
    --motivo nessun_movimento|reimportato --nota "..."
uv run python -m app.importers.cli dataset --tenant lorvani data/synthetic/seed-42
uv run python -m app.importers.cli report --tenant lorvani [--csv percorso]
"""

import argparse
import fnmatch
import getpass
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from sqlalchemy.orm import Session

from app import clock
from app.config import ConfigError, TenantConfig, load_tenant_config, sync_tenant
from app.db import get_session, refresh_statistics
from app.importers import bank, report
from app.importers.common import FileResult, run_file
from app.importers.customers import handle_customers_csv
from app.importers.invoices import handle_fatturapa, link_pending_credit_notes
from app.importers.invoices_csv import handle_invoices_csv
from app.models import Tenant
from app.models.enums import SourceKind
from app.receivables.apply import update_schedule
from app.reconciliation.bank_data import BankDataError, release_block
from app.reconciliation.engine import reconcile
from app.reconciliation.llm import proposer_from_config

ROOT = Path(__file__).resolve().parents[2]
INVOICE_SUFFIXES = (".xml", ".p7m")
# Nomi usati se la configurazione non ne indica altri.
DEFAULT_CUSTOMERS = "anagrafica_clienti.csv"
DEFAULT_SCHEDULE = "scadenzario_gestionale.csv"
DEFAULT_STATEMENTS = "estratto_conto_*.csv"


def invoice_files(paths: list[Path]) -> list[Path]:
    out = []
    for p in paths:
        if p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.suffix.lower() in INVOICE_SUFFIXES)
        else:
            out.append(p)
    return out


def import_invoices(session: Session, cfg: TenantConfig, tenant: Tenant, paths: list[Path],
                    analyze: bool = True):  # fmt: skip
    """`analyze`: statistiche aggiornate alla fine (chi importa più cose insieme lo fa una
    volta sola, in fondo)."""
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
    if analyze:
        refresh_statistics(session)
    session.commit()
    return results


def import_customers(session, cfg, tenant, path: Path) -> FileResult:
    return run_file(session, cfg, tenant, path, SourceKind.CUSTOMERS_CSV, handle_customers_csv)


def import_bank(
    session,
    cfg,
    tenant,
    path: Path,
    account: str | None = None,
    until: date | None = None,
    analyze: bool = True,
) -> FileResult:
    """Estratto conto (CSV o camt.053, riconosciuto dal contenuto): importazione idempotente,
    poi la data fino a cui arriva (`until` indicata a mano, altrimenti dal file)."""
    if bank.detect_format(path.read_bytes()) == "camt053":
        kind, handler = SourceKind.BANK_STATEMENT_CAMT053, bank.handle_camt053
    else:
        kind, handler = SourceKind.BANK_STATEMENT_CSV, bank.make_handler(account)
    result = run_file(session, cfg, tenant, path, kind, handler)
    bank.record_statement(session, cfg, tenant, path, account, until, result)
    if analyze:
        refresh_statistics(session)
    return result


def dataset_files(cfg: TenantConfig, folder: Path) -> dict[str, list[Path]]:
    """I file di una cartella di dati, con i nomi e le fonti indicati in configurazione
    (`imports.source`, `file` di ogni sorgente, `bank_statement_csv.accounts`)."""
    customers = folder / ((cfg.customers_csv and cfg.customers_csv.file) or DEFAULT_CUSTOMERS)
    invoices = []
    if "fatturapa" in cfg.import_sources and (folder / cfg.invoice_folder).is_dir():
        invoices.append(folder / cfg.invoice_folder)
    if "invoices_csv" in cfg.import_sources:
        schedule = folder / (cfg.invoices_csv.file or DEFAULT_SCHEDULE)
        if schedule.exists():
            invoices.append(schedule)
    patterns = list(cfg.bank_file_accounts) or [DEFAULT_STATEMENTS]
    statements = sorted(
        p
        for p in folder.iterdir()
        if p.is_file()
        and (
            any(fnmatch.fnmatch(p.name, pattern) for pattern in patterns)
            # camt.053: il conto è nel file, il nome non conta
            or (
                p.suffix.lower() == ".xml"
                and bank.detect_format(p.read_bytes()[:4096]) == "camt053"
            )
        )
    )
    return {
        "anagrafica": [customers] if customers.exists() else [],
        "fatture": invoices,
        "estratti": statements,
    }


def import_dataset(session: Session, cfg: TenantConfig, tenant: Tenant, folder: Path):
    """Ordine: anagrafica, fatture XML, scadenzario del gestionale, estratti conto;
    poi scadenzario e riconciliazione."""
    results = []
    files = dataset_files(cfg, folder)
    if files["anagrafica"]:
        results.append(import_customers(session, cfg, tenant, files["anagrafica"][0]))
    results += import_invoices(session, cfg, tenant, files["fatture"], analyze=False)
    for path in files["estratti"]:
        results.append(import_bank(session, cfg, tenant, path, analyze=False))
    # Scadenze mancanti e note di credito, poi riconciliazione degli incassi
    # (entrambe idempotenti: rilanciate non cambiano nulla).
    update_schedule(session, cfg, tenant)
    reconcile(session, cfg, tenant, llm=proposer_from_config(cfg))
    refresh_statistics(session)  # una volta, dopo anche le allocazioni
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
    stamp = clock.now().strftime("%Y%m%d-%H%M%S")
    path = csv_path or ROOT / "data" / "reports" / f"anomalie_{cfg.slug}_{stamp}.csv"
    report.write_csv(lines, path)
    print(f"\nReport completo: {path}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Importazione dati")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("tenant", help="crea/aggiorna l'azienda dalla configurazione")
    p.add_argument("slug")
    p = sub.add_parser("sblocca-estratto", help="sblocco di un estratto che non quadra o non "
                       "continua il precedente")  # fmt: skip
    p.add_argument("--tenant", required=True)
    p.add_argument("blocco", type=int)
    p.add_argument("--motivo", required=True, choices=["nessun_movimento", "reimportato"])
    p.add_argument("--nota", required=True)
    p.add_argument("--utente", default=getpass.getuser())
    for name in ("fatture", "anagrafica", "estratto-conto", "dataset", "report"):
        p = sub.add_parser(name)
        p.add_argument("--tenant", required=True)
        if name != "report":
            p.add_argument("paths", nargs="+", type=Path)
        if name == "estratto-conto":
            p.add_argument("--conto", default=None, help="chiave del conto in bank_accounts")
            p.add_argument(
                "--al",
                type=date.fromisoformat,
                default=None,
                help="estratto aggiornato al AAAA-MM-GG (se il file non lo dice)",
            )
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
        elif args.command == "sblocca-estratto":
            try:
                release_block(session, tenant, args.blocco, args.utente, args.motivo, args.nota,
                              clock.today())  # fmt: skip
            except BankDataError as exc:
                sys.exit(f"Errore: {exc}")
            session.commit()
            print(f"Blocco {args.blocco} sbloccato ({args.motivo})")
        elif args.command == "fatture":
            print_results(import_invoices(session, cfg, tenant, args.paths))
        elif args.command == "anagrafica":
            print_results([import_customers(session, cfg, tenant, p) for p in args.paths])
        elif args.command == "estratto-conto":
            print_results(
                [import_bank(session, cfg, tenant, p, args.conto, args.al) for p in args.paths]
            )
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
