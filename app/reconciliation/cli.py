"""Comandi della riconciliazione.

uv run python -m app.reconciliation.cli esegui --tenant lorvani
uv run python -m app.reconciliation.cli coda --tenant lorvani
uv run python -m app.reconciliation.cli conferma --tenant lorvani MOVIMENTO
uv run python -m app.reconciliation.cli rifiuta --tenant lorvani MOVIMENTO --motivo "..."
uv run python -m app.reconciliation.cli abbina --tenant lorvani MOVIMENTO RATA[:IMPORTO] ...
uv run python -m app.reconciliation.cli ignora --tenant lorvani MOVIMENTO --motivo "..."
uv run python -m app.reconciliation.cli annulla --tenant lorvani MOVIMENTO --motivo "..."
uv run python -m app.reconciliation.cli iban --tenant lorvani [ID --conferma|--rifiuta]

MOVIMENTO e RATA sono gli id mostrati da `coda`. Chi decide: --utente (predefinito: utente
del sistema operativo).
"""

import argparse
import getpass
import sys
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import ConfigError, load_tenant_config
from app.db import bind_tenant, get_session
from app.models import (
    Allocation,
    BankTransaction,
    Customer,
    CustomerBankAccount,
    Installment,
    Invoice,
    ReconciliationResult,
    Tenant,
)
from app.models.enums import AllocationStatus, BankAccountStatus, ReconciliationOutcome
from app.reconciliation import manual
from app.reconciliation.engine import queue_counts, reconcile
from app.reconciliation.llm import proposer_from_config


def _eur(value) -> str:
    return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def print_run(result) -> None:
    print(f"Movimenti elaborati: {result.processed} (invariati {result.unchanged})")
    for outcome, n in sorted(result.by_outcome.items()):
        print(f"  {outcome:<10} {n}")
    print(
        f"Allocazioni create: {result.allocations}, annullate (RiBa insolute): "
        f"{result.cancelled}; IBAN imparati {result.ibans_learned}, "
        f"suggeriti {result.ibans_suggested}"
    )
    if result.llm_calls:
        print(f"Chiamate LLM: {result.llm_calls}")
    if result.by_rule:
        print("Per regola: " + ", ".join(f"{k} {v}" for k, v in sorted(result.by_rule.items())))


def print_queue(session, tenant) -> None:
    names = dict(
        session.execute(
            select(Customer.id, Customer.legal_name).where(Customer.tenant_id == tenant.id)
        ).all()
    )
    rows = session.execute(
        select(BankTransaction, ReconciliationResult)
        .join(
            ReconciliationResult,
            (ReconciliationResult.tenant_id == BankTransaction.tenant_id)
            & (ReconciliationResult.bank_transaction_id == BankTransaction.id),
        )
        .where(
            BankTransaction.tenant_id == tenant.id,
            ReconciliationResult.outcome.in_(
                [ReconciliationOutcome.PROPOSED, ReconciliationOutcome.QUEUED]
            ),
        )
        .order_by(ReconciliationResult.outcome, BankTransaction.booking_date)
    ).all()
    print(f"Da gestire: {len(rows)} — " + ", ".join(
        f"{k} {v}" for k, v in sorted(queue_counts(session, tenant.id).items())
    ))  # fmt: skip
    for tx, res in rows:
        who = names.get(res.customer_id, "-")
        print(
            f"\n[{res.outcome}] movimento {tx.id}  {tx.booking_date}  {_eur(tx.amount)} EUR  "
            f"regola {res.rule}"
        )
        print(f"  ordinante: {tx.payer_name or '-'}  cliente: {who}")
        print(f"  causale:   {tx.description or '-'}")
        if res.reason:
            print(f"  motivo:    {res.reason}")
        proposals = session.execute(
            select(Allocation, Installment.seq, Invoice.number)
            .join(Installment, Installment.id == Allocation.installment_id)
            .join(Invoice, Invoice.id == Installment.invoice_id)
            .where(
                Allocation.tenant_id == tenant.id,
                Allocation.bank_transaction_id == tx.id,
                Allocation.status == AllocationStatus.PROPOSED,
            )
        ).all()
        for a, seq, number in proposals:
            print(f"  proposta:  rata {a.installment_id} (fattura {number} rata {seq}) "
                  f"{_eur(a.amount)} EUR, confidenza {a.confidence}")  # fmt: skip


def print_ibans(session, tenant) -> None:
    rows = session.execute(
        select(CustomerBankAccount, Customer.legal_name)
        .join(Customer, Customer.id == CustomerBankAccount.customer_id)
        .where(
            CustomerBankAccount.tenant_id == tenant.id,
            CustomerBankAccount.status == BankAccountStatus.SUGGESTED,
        )
    ).all()
    print(f"IBAN suggeriti da confermare: {len(rows)}")
    for row, name in rows:
        print(f"  {row.id}: {row.iban} -> {name} ({row.note})")


def parse_targets(values: list[str]) -> list[tuple[int, Decimal | None]]:
    out = []
    for v in values:
        rid, _, amount = v.partition(":")
        try:
            out.append((int(rid), Decimal(amount.replace(",", ".")) if amount else None))
        except (ValueError, InvalidOperation) as exc:
            raise manual.ManualError(
                f"rata non valida: {v!r} (formato RATA o RATA:IMPORTO)"
            ) from exc
    return out


def main(argv: list[str] | None = None) -> None:  # noqa: C901  # un ramo per comando
    parser = argparse.ArgumentParser(description="Riconciliazione incassi")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("esegui", "coda", "conferma", "rifiuta", "abbina", "ignora", "annulla", "iban"):
        p = sub.add_parser(name)
        p.add_argument("--tenant", required=True)
        p.add_argument("--utente", default=getpass.getuser())
        if name in ("conferma", "rifiuta", "abbina", "ignora", "annulla"):
            p.add_argument("movimento", type=int)
        if name in ("rifiuta", "ignora", "annulla"):
            p.add_argument("--motivo", required=True)
        if name == "abbina":
            p.add_argument("rate", nargs="+", help="RATA o RATA:IMPORTO")
        if name == "iban":
            p.add_argument("id", type=int, nargs="?")
            g = p.add_mutually_exclusive_group()
            g.add_argument("--conferma", action="store_true")
            g.add_argument("--rifiuta", action="store_true")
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
        if args.command == "esegui":
            print_run(reconcile(session, cfg, tenant, llm=proposer_from_config(cfg)))
            session.commit()
            return
        if args.command == "coda":
            print_queue(session, tenant)
            print()
            print_ibans(session, tenant)
            return
        if args.command == "iban" and args.id is None:
            print_ibans(session, tenant)
            return
        ctx = manual.Context.make(session, tenant, args.utente)
        if args.command == "conferma":
            done = manual.confirm(ctx, args.movimento)
            print(f"Confermate {len(done)} allocazioni")
        elif args.command == "rifiuta":
            manual.reject(ctx, args.movimento, args.motivo)
            print("Proposta rifiutata: il movimento resta in coda")
        elif args.command == "abbina":
            done = manual.allocate(ctx, args.movimento, parse_targets(args.rate))
            print(f"Create {len(done)} allocazioni confermate")
        elif args.command == "ignora":
            manual.ignore(ctx, args.movimento, args.motivo)
            print("Movimento ignorato")
        elif args.command == "annulla":
            done = manual.cancel(ctx, args.movimento, args.motivo)
            print(f"Annullate {len(done)} allocazioni: il movimento torna in coda")
        elif args.command == "iban":
            if not (args.conferma or args.rifiuta):
                sys.exit("indicare --conferma o --rifiuta")
            row = manual.decide_iban(ctx, args.id, accept=args.conferma)
            print(f"IBAN {row.iban}: {row.status}")
        session.commit()
    except manual.ManualError as exc:
        session.rollback()
        sys.exit(f"Errore: {exc}")
    except IntegrityError as exc:  # controlli del database: oltre il dovuto o il disponibile
        session.rollback()
        sys.exit(f"Rifiutato dal database: {exc.orig}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
