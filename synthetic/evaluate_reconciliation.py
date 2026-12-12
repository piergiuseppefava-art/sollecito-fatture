"""Misura della riconciliazione sul dataset sintetico, confrontata con il file di verità.

uv run python -m synthetic.evaluate_reconciliation data/synthetic/seed-42 [--tenant lorvani]
    [--importa --test-db]  (importa nel database di test e alla fine annulla tutto)

Legge lo stato del database (dopo `app.reconciliation.cli esegui`) e la cartella verita/.
Il codice dell'applicazione non legge mai la verità: lo fa solo questo script.

Per ogni movimento:
- auto_corretto: allocazioni confermate in automatico identiche alla verità (rata e importo;
  per le RiBa insolute anche l'annullamento);
- auto_equivalente: stesse fatture e stessi importi per fattura, ma ripartiti diversamente
  tra le rate della stessa fattura (il sistema imputa alla rata più vecchia, art. 1193 c.c.;
  il generatore a volte a una rata successiva). Il residuo della fattura è identico;
- auto_errato: qualunque altra conferma automatica (deve essere zero);
- proposta_corretta / proposta_errata: abbinamento proposto, da confermare;
- coda: lasciato a una persona;
- non_abbinato_corretto: la verità non ha allocazioni e il sistema non ne ha confermate
  (movimenti estranei, secondo bonifico del pagamento doppio).
"""

import argparse
import csv
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TenantConfig, load_tenant_config, sync_tenant
from app.db import bind_tenant, get_engine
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

CUSTOMER_CATEGORIES = {"incasso_cliente", "riba"}
AUTO_OUTCOMES = {ReconciliationOutcome.MATCHED, ReconciliationOutcome.REVERSED}


@dataclass
class Evaluation:
    per_tx: dict[tuple[str, str], str] = field(default_factory=dict)
    customer_payments: Counter = field(default_factory=Counter)
    other: Counter = field(default_factory=Counter)
    by_case: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    by_rule: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    errors: list[str] = field(default_factory=list)
    residual_mismatch: list[str] = field(default_factory=list)
    residual_mismatch_kinds: Counter = field(default_factory=Counter)
    installments_checked: int = 0
    ibans: Counter = field(default_factory=Counter)
    iban_errors: list[str] = field(default_factory=list)

    @property
    def total_customer(self) -> int:
        return sum(self.customer_payments.values())

    def pct(self, *keys: str) -> float:
        n = self.total_customer
        return 100 * sum(self.customer_payments[k] for k in keys) / n if n else 0.0

    @property
    def auto_wrong(self) -> int:
        return self.customer_payments["auto_errato"] + self.other["auto_errato"]


def _read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def evaluate(session: Session, cfg: TenantConfig, tenant: Tenant, folder: Path) -> Evaluation:  # noqa: C901  # misura sui dati sintetici
    truth = folder / "verita"
    movements = {(r["conto"], r["riferimento"]): r for r in _read(truth / "movimenti.csv")}
    truth_allocs: dict[tuple[str, str], list[tuple]] = defaultdict(list)
    for r in _read(truth / "allocazioni.csv"):
        if r["origine"] == "movimento":
            status = "cancelled" if r["stato"] == "annullata" else "confirmed"
            truth_allocs[(r["conto"], r["riferimento"])].append(
                (r["fattura_numero"], r["fattura_data"], int(r["rata"]), Decimal(r["importo"]),
                 status)
            )  # fmt: skip
    account_key = {a.iban: a.key for a in cfg.bank_accounts}

    txs = {
        t.id: t
        for t in session.scalars(
            select(BankTransaction).where(BankTransaction.tenant_id == tenant.id)
        )
    }
    results = {
        r.bank_transaction_id: r
        for r in session.scalars(
            select(ReconciliationResult).where(ReconciliationResult.tenant_id == tenant.id)
        )
    }
    ours: dict[int, list[tuple]] = defaultdict(list)
    rows = session.execute(
        select(Allocation, Installment.seq, Invoice.number, Invoice.issue_date)
        .join(Installment, Installment.id == Allocation.installment_id)
        .join(Invoice, Invoice.id == Installment.invoice_id)
        .where(Allocation.tenant_id == tenant.id, Allocation.bank_transaction_id.is_not(None))
    )
    for a, seq, number, issue in rows:
        ours[a.bank_transaction_id].append(
            (number, issue.isoformat(), seq, a.amount, a.status, a.method)
        )

    ev = Evaluation()
    for tx_id, tx in txs.items():
        key = (account_key.get(tx.account_iban, "?"), tx.bank_reference or "")
        t = movements.get(key)
        if t is None:
            ev.errors.append(f"movimento {key} non presente nella verità")
            continue
        res = results.get(tx_id)
        outcome = res.outcome if res else "senza_esito"
        expected = sorted(truth_allocs.get(key, []))
        auto = sorted(
            a[:5] for a in ours[tx_id]
            if a[4] in (AllocationStatus.CONFIRMED, AllocationStatus.CANCELLED) and a[5] != "manual"
        )  # fmt: skip
        proposed = sorted(a[:4] for a in ours[tx_id] if a[4] == AllocationStatus.PROPOSED)

        def per_invoice(allocs):
            out: Counter = Counter()
            for number, issue, _seq, amount, *_ in allocs:
                out[(number, issue)] += amount
            return out

        if auto:
            if auto == expected:
                verdict = "auto_corretto"
            elif per_invoice(auto) == per_invoice(expected) and {a[4] for a in auto} == {
                a[4] for a in expected
            }:
                verdict = "auto_equivalente"
            else:
                verdict = "auto_errato"
                ev.errors.append(
                    f"{key} {t['categoria']} casi={t['casi'] or '-'} "
                    f"regola={res.rule if res else '-'}"
                    f": nostro {auto} verità {expected}"
                )
        elif proposed:
            same = proposed == sorted(e[:4] for e in expected if e[4] == "confirmed")
            verdict = "proposta_corretta" if same else "proposta_errata"
        elif expected and any(e[4] == "confirmed" for e in expected):
            queued = outcome == ReconciliationOutcome.QUEUED
            verdict = "coda" if queued else f"non_abbinato_{outcome}"
        else:
            verdict = "non_abbinato_corretto"
        ev.per_tx[key] = verdict
        if t["categoria"] in CUSTOMER_CATEGORIES:
            ev.customer_payments[verdict] += 1
        else:
            ev.other[f"{t['categoria']}:{outcome}"] += 1
            if verdict == "auto_errato":
                ev.other["auto_errato"] += 1
        for case in (t["casi"] or "").split() or ["(nessun caso)"]:
            if t["categoria"] in CUSTOMER_CATEGORIES:
                ev.by_case[case][verdict] += 1
        if res and t["categoria"] in CUSTOMER_CATEGORIES:
            ev.by_rule[res.rule][verdict] += 1

    _check_residuals(session, tenant, truth, ev)
    _check_ibans(session, tenant, movements, txs, account_key, ev)
    return ev


def _check_residuals(session: Session, tenant: Tenant, truth: Path, ev: Evaluation) -> None:
    """Residuo di ogni rata nel database contro rate_al_riferimento.csv."""
    from app.models.views import installment_balance as ib

    db = {}
    rows = session.execute(
        select(Invoice.number, Invoice.issue_date, ib.c.seq, ib.c.residual, ib.c.pending_amount)
        .join(ib, (ib.c.invoice_id == Invoice.id) & (ib.c.tenant_id == Invoice.tenant_id))
        .where(Invoice.tenant_id == tenant.id)
    )
    for number, issue, seq, residual, pending in rows:
        db[(number, issue.isoformat(), int(seq))] = (Decimal(residual), Decimal(pending))
    for r in _read(truth / "rate_al_riferimento.csv"):
        key = (r["fattura_numero"], r["fattura_data"], int(r["rata"]))
        ev.installments_checked += 1
        if key not in db:
            ev.residual_mismatch.append(f"{key}: rata assente nel database")
            ev.residual_mismatch_kinds["assente"] += 1
            continue
        residual, pending = db[key]
        expected = Decimal(r["residuo"])
        if residual != expected:
            kind = "con_proposta" if pending > 0 else (
                "residuo_maggiore" if residual > expected else "residuo_minore"
            )  # fmt: skip
            ev.residual_mismatch_kinds[kind] += 1
            ev.residual_mismatch.append(
                f"{key} casi={r['casi'] or '-'}: database {residual} verità {expected}"
                f"{' (proposta in attesa)' if pending else ''}"
            )


def _check_ibans(session, tenant, movements, txs, account_key, ev: Evaluation) -> None:
    """Ogni IBAN imparato deve appartenere a quel cliente secondo la verità."""
    owner: dict[str, set[str]] = defaultdict(set)
    for tx in txs.values():
        t = movements.get((account_key.get(tx.account_iban, "?"), tx.bank_reference or ""))
        if t and tx.payer_iban and t["codice_cliente"] and t["pagatore_terzo"] == "0":
            owner[tx.payer_iban].add(t["codice_cliente"])
    codes = dict(
        session.execute(
            select(Customer.id, Customer.erp_code).where(Customer.tenant_id == tenant.id)
        ).all()
    )
    for row in session.scalars(
        select(CustomerBankAccount).where(CustomerBankAccount.tenant_id == tenant.id)
    ):
        code = codes.get(row.customer_id)
        right = code in owner.get(row.iban, set())
        ev.ibans[f"{row.status}:{'giusto' if right else 'non_del_cliente'}"] += 1
        if row.status == BankAccountStatus.CONFIRMED and not right:
            ev.iban_errors.append(f"IBAN {row.iban} confermato per {code}: {row.note}")


def print_evaluation(ev: Evaluation) -> None:
    n = ev.total_customer
    cp = ev.customer_payments
    print(f"Incassi da clienti (bonifici e RiBa): {n}")
    for label, keys in [
        ("abbinati in automatico, corretti", ["auto_corretto"]),
        ("abbinati in automatico, equivalenti (stessa fattura)", ["auto_equivalente"]),
        ("abbinati in automatico, SBAGLIATI", ["auto_errato"]),
        ("proposti, corretti (da confermare)", ["proposta_corretta"]),
        ("proposti, sbagliati (da correggere)", ["proposta_errata"]),
        ("in coda manuale", ["coda"]),
        ("non abbinati, come nella verità", ["non_abbinato_corretto"]),
    ]:
        print(f"  {label:<55} {sum(cp[k] for k in keys):>5}  {ev.pct(*keys):5.1f}%")
    others = {
        k: v
        for k, v in cp.items()
        if k.startswith("non_abbinato_") and k != "non_abbinato_corretto"
    }
    for k, v in sorted(others.items()):
        print(f"  {k:<55} {v:>5}")
    print(
        f"\nSenza intervento manuale (automatici corretti + equivalenti): "
        f"{ev.pct('auto_corretto', 'auto_equivalente'):.1f}%"
    )
    print(f"Abbinamenti automatici sbagliati (tutti i movimenti): {ev.auto_wrong}")

    print("\nAltri movimenti (categoria nella verità : esito):")
    for k, v in sorted(ev.other.items()):
        if k != "auto_errato":
            print(f"  {k:<45} {v:>5}")

    print("\nPer caso difficile:")
    for case in sorted(ev.by_case):
        counts = ", ".join(f"{k} {v}" for k, v in sorted(ev.by_case[case].items()))
        print(f"  {case:<26} {counts}")
    print("\nPer regola che ha deciso:")
    for rule in sorted(ev.by_rule):
        counts = ", ".join(f"{k} {v}" for k, v in sorted(ev.by_rule[rule].items()))
        print(f"  {rule:<34} {counts}")

    print(
        f"\nResidui delle rate al 31/10/2026: {ev.installments_checked} controllate, "
        f"{len(ev.residual_mismatch)} diverse dalla verità "
        f"({', '.join(f'{k} {v}' for k, v in sorted(ev.residual_mismatch_kinds.items())) or '-'})"
    )
    print("IBAN imparati: " + (", ".join(f"{k} {v}" for k, v in sorted(ev.ibans.items())) or "-"))
    for e in ev.iban_errors[:10]:
        print(f"  {e}")
    if ev.errors:
        print(f"\nErrori ({len(ev.errors)}):")
        for e in ev.errors[:20]:
            print(f"  {e}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Misura della riconciliazione sulla verità")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--tenant", default="lorvani")
    parser.add_argument("--differenze", action="store_true", help="elenca i residui diversi")
    parser.add_argument("--importa", action="store_true", help="importa prima il dataset")
    parser.add_argument("--test-db", action="store_true", help="usa TEST_DATABASE_URL")
    args = parser.parse_args(argv)
    cfg = load_tenant_config(args.tenant)
    connection = get_engine(test=args.test_db).connect()
    outer = connection.begin()
    # Con --importa tutto avviene in una transazione che alla fine si annulla.
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        if args.importa:
            from app.importers.cli import import_dataset

            tenant = sync_tenant(session, cfg)
            import_dataset(session, cfg, tenant, args.folder)
        else:
            tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
            if tenant is None:
                sys.exit(f"Azienda {cfg.slug} non presente: usare --importa")
        bind_tenant(session, tenant.id)
        ev = evaluate(session, cfg, tenant, args.folder)
        print_evaluation(ev)
        if args.differenze:
            for line in ev.residual_mismatch:
                print(f"  {line}")
        sys.exit(1 if ev.auto_wrong else 0)
    finally:
        session.close()
        outer.rollback()
        connection.close()


if __name__ == "__main__":
    main()
