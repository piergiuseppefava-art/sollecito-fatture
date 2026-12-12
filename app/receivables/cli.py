"""Comandi dello scadenzario.

uv run python -m app.receivables.cli aggiorna --tenant lorvani
uv run python -m app.receivables.cli scadenzario --tenant lorvani [--al 2026-10-31] [--csv DIR]
"""

import argparse
import csv
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import select

from app import clock
from app.config import ConfigError, load_tenant_config
from app.db import bind_tenant, get_session
from app.models import Customer, Tenant
from app.receivables.aging import (
    UNDATED,
    bucket_labels,
    customer_balances,
    installment_lines,
    totals_by_bucket,
)
from app.receivables.apply import update_schedule

ROOT = Path(__file__).resolve().parents[2]


def _eur(value) -> str:
    return f"{value:>14,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def print_aging(session, cfg, tenant, as_of: date, top: int = 15) -> list:
    balances = customer_balances(session, cfg, tenant.id, as_of)
    totals = totals_by_bucket(balances)
    labels = bucket_labels(cfg.scheduling.aging_buckets)
    print(f"Scadenzario al {as_of.isoformat()} — {tenant.legal_name}")
    for label in labels + [UNDATED, "credito_disponibile"]:
        print(f"  {label:<20} {_eur(totals.get(label, 0))}")
    overdue = [b for b in balances if b.overdue > 0]
    print(f"\nClienti con scaduto: {len(overdue)} (primi {min(top, len(overdue))})")
    for b in overdue[:top]:
        flags = " [abbinamento in attesa]" if b.has_pending_match else ""
        print(
            f"  {b.erp_code or '-':<7} {b.legal_name[:38]:<38} scaduto {_eur(b.overdue)}  "
            f"max {b.max_days_overdue:>3} gg{flags}"
        )
    return balances


def write_csv(session, cfg, tenant, as_of: date, folder: Path) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = as_of.isoformat()
    rows = session.execute(
        select(Customer.id, Customer.erp_code).where(Customer.tenant_id == tenant.id)
    )
    codes = {cid: code for cid, code in rows}
    rate_path = folder / f"scadenzario_{cfg.slug}_{stamp}.csv"
    with rate_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\n")
        w.writerow(
            [
                "codice_cliente",
                "documento",
                "numero",
                "data",
                "rata",
                "scadenza",
                "scadenza_utile",
                "origine_scadenza",
                "importo",
                "incassato",
                "residuo",
                "in_attesa",
                "giorni_ritardo",
                "fascia",
            ]
        )
        for line in installment_lines(session, cfg, tenant.id, as_of):
            w.writerow(
                [
                    codes.get(line.customer_id) or "",
                    line.document_type,
                    line.number,
                    line.issue_date.isoformat(),
                    line.seq,
                    line.due_date.isoformat() if line.due_date else "",
                    line.effective_due_date.isoformat() if line.effective_due_date else "",
                    line.due_date_source or "",
                    line.amount,
                    line.allocated,
                    line.residual,
                    line.pending,
                    "" if line.days_overdue is None else line.days_overdue,
                    line.bucket,
                ]
            )
    labels = bucket_labels(cfg.scheduling.aging_buckets)
    balance_path = folder / f"saldi_{cfg.slug}_{stamp}.csv"
    with balance_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\n")
        w.writerow(
            [
                "codice_cliente",
                "cliente",
                "scaduto",
                "a_scadere",
                "senza_scadenza",
                *labels,
                "credito_disponibile",
                "saldo_netto",
                "rata_piu_vecchia",
                "giorni_ritardo_max",
                "abbinamento_in_attesa",
            ]
        )
        for b in customer_balances(session, cfg, tenant.id, as_of):
            w.writerow(
                [
                    b.erp_code or "",
                    b.legal_name,
                    b.overdue,
                    b.not_due,
                    b.undated,
                    *(b.buckets[label] for label in labels),
                    b.unapplied_credit,
                    b.net,
                    b.oldest_overdue_due.isoformat() if b.oldest_overdue_due else "",
                    b.max_days_overdue,
                    int(b.has_pending_match),
                ]
            )
    return rate_path, balance_path


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Scadenzario")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("aggiorna", "scadenzario"):
        p = sub.add_parser(name)
        p.add_argument("--tenant", required=True)
        if name == "scadenzario":
            p.add_argument("--al", type=date.fromisoformat, default=clock.today())
            p.add_argument("--csv", type=Path, default=None, help="cartella per i CSV")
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
        bind_tenant(session, tenant.id)
        if args.command == "aggiorna":
            result = update_schedule(session, cfg, tenant)
            session.commit()
            print(
                f"Scadenze calcolate: {result.due_dates_filled} "
                f"(rate aggiunte dividendo una rata unica: {result.installments_added})"
            )
            print(
                f"Note di credito applicate: {result.credit_note_allocations} allocazioni, "
                f"{result.credit_note_amount} EUR"
            )
            if result.unresolved:
                print(
                    f"Senza termini utilizzabili ({len(result.unresolved)}): "
                    + ", ".join(result.unresolved[:10])
                )
        else:
            print_aging(session, cfg, tenant, args.al)
            folder = args.csv or ROOT / "data" / "reports"
            paths = write_csv(session, cfg, tenant, args.al, folder)
            print("\nCSV: " + ", ".join(str(p) for p in paths))
    finally:
        session.close()


if __name__ == "__main__":
    main()
