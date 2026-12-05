"""Demo della Fase 12: la giornata di lunedì 7 settembre 2026 in Officine Metalliche Lorvani.

    mailpit                                   # in un altro terminale
    uv run python -m scripts.demo.giornata_7_settembre [--giorno 2026-09-07] [--tieni-mailpit]
    SOLLECITO_DB=demo SOLLECITO_OGGI=2026-09-07 uv run uvicorn app.api.main:app --port 8000

Il servizio è attivo da novembre 2025: lo script rifà il database della demo fino al giorno
prima (come `giornata_12_marzo`) e in più fa lavorare un operatore simulato, che ha chiuso la coda
di riconciliazione giorno per giorno secondo la verità del dataset. Restano da gestire solo i
movimenti degli ultimi giorni, quelli che la demo mostra. Poi controlla che il giorno abbia
quello che il copione (docs/DEMO.md) racconta e stampa i numeri da dire. Crea anche l'utente
della demo (Giulia Ferri, ufficio crediti): indirizzo, email e password in
`data/demo/accesso-demo.txt` (fuori dal repository; se c'è già, la password resta la stessa).

Nessuna chiamata a Claude qui: la riconciliazione con il modello è spenta per Lorvani; le
risposte dei clienti si classificano durante la demo (circa 2 chiamate).
"""

import argparse
import csv
import re
import secrets
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import TenantConfig, load_tenant_config
from app.dunning.engine import run_day
from app.models import BankTransaction, Installment, Invoice, ReconciliationResult, Tenant
from app.models.enums import ReconciliationOutcome
from app.reconciliation import manual
from app.reconciliation.engine import reconcile
from app.reporting.overview import overview
from scripts.demo.giornata_12_marzo import prepare_day
from scripts.demo.posta_12_marzo import DATASET, ROOT, check_mailpit, demo_url
from web import auth

DAY = date(2026, 9, 7)
KEEP_DAYS = 7  # la coda degli ultimi giorni resta da gestire: è quella che si mostra
OPERATOR = "operatore (storico demo)"
PENDING = (ReconciliationOutcome.PROPOSED, ReconciliationOutcome.QUEUED)
ACCESS = ROOT / "data" / "demo" / "accesso-demo.txt"
DEMO_USER = ("giulia.ferri@lorvani.example", "Giulia Ferri", "operator")
ADDRESS = "http://127.0.0.1:8000"


class DemoNotReady(Exception):
    """Il giorno scelto non ha quello che il copione racconta."""


def _truth(folder: Path) -> tuple[dict[str, dict], dict[str, list[dict]]]:
    with open(folder / "verita" / "movimenti.csv", encoding="utf-8") as f:
        moves = {r["riferimento"]: r for r in csv.DictReader(f)}
    allocs: dict[str, list[dict]] = defaultdict(list)
    with open(folder / "verita" / "allocazioni.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["origine"] == "movimento" and r["stato"] == "confermata":
                allocs[r["riferimento"]].append(r)
    return moves, allocs


def resolve_backlog(session: Session, tenant: Tenant, before: date, folder: Path = DATASET) -> int:
    """L'operatore simulato chiude la coda arretrata (movimenti prima di `before`) come avrebbe
    fatto giorno per giorno: incassi dei clienti abbinati alle rate della verità, il resto
    escluso. Restituisce quanti movimenti ha chiuso."""
    moves, allocs = _truth(folder)
    ctx = manual.Context.make(session, tenant, OPERATOR)
    rows = session.execute(
        select(BankTransaction)
        .join(ReconciliationResult, ReconciliationResult.bank_transaction_id == BankTransaction.id)
        .where(
            BankTransaction.tenant_id == tenant.id,
            BankTransaction.booking_date < before,
            ReconciliationResult.outcome.in_(PENDING),
        )
        .order_by(BankTransaction.booking_date, BankTransaction.id)
    ).scalars().all()  # fmt: skip
    for tx in rows:
        truth = moves.get(tx.bank_reference or "")
        targets = allocs.get(tx.bank_reference or "", [])
        if truth is None or truth["categoria"] != "incasso_cliente" or not targets:
            manual.ignore(ctx, tx.id, "non è un incasso da clienti (storico della demo)")
            continue
        pairs = [(_installment(session, tenant, t), Decimal(t["importo"])) for t in targets]
        manual.allocate(ctx, tx.id, pairs)
    return len(rows)


def _installment(session: Session, tenant: Tenant, t: dict) -> int:
    inst = session.execute(
        select(Installment.id)
        .join(Invoice, Invoice.id == Installment.invoice_id)
        .where(
            Invoice.tenant_id == tenant.id,
            Invoice.number == t["fattura_numero"],
            Invoice.issue_date == date.fromisoformat(t["fattura_data"]),
            Installment.seq == int(t["rata"]),
        )
    ).scalar_one_or_none()  # fmt: skip
    if inst is None:
        raise DemoNotReady(f"rata della verità non trovata: {t['fattura_numero']} rata {t['rata']}")
    return inst


def day_cases(day: date, folder: Path = DATASET) -> Counter:
    """Casi difficili dell'estratto del giorno, dalla verità (acconti, RiBa insolute...)."""
    moves, _ = _truth(folder)
    return Counter(
        case
        for m in moves.values()
        if m["data_contabile"] == day.isoformat()
        for case in m["casi"].split("|")
        if case
    )


def check_day(session: Session, cfg: TenantConfig, tenant: Tenant, day: date) -> dict:
    """I numeri e i casi del giorno; DemoNotReady se manca qualcosa che il copione usa.
    La coda prima dell'estratto del giorno può essere vuota: con un operatore che la chiude
    ogni giorno è normale; il caso da decidere arriva con l'estratto del giorno."""
    ov = overview(session, cfg, tenant.id, day, months=12)
    over60 = sum(v for k, v in ov.buckets.items() if k not in ("1-30", "31-60"))
    queue = session.execute(
        select(BankTransaction, ReconciliationResult)
        .join(ReconciliationResult, ReconciliationResult.bank_transaction_id == BankTransaction.id)
        .where(BankTransaction.tenant_id == tenant.id, ReconciliationResult.outcome.in_(PENDING))
        .order_by(BankTransaction.booking_date)
    ).all()  # fmt: skip
    # Le azioni che il motore proporrà oggi: provate e annullate.
    nested = session.begin_nested()
    result = run_day(session, cfg, tenant, day)
    levels = Counter(result.actions)
    nested.rollback()
    problems = []
    if ov.overdue <= 0:
        problems.append("nessuno scaduto da mostrare in panoramica")
    cases = day_cases(day)
    if not cases:
        problems.append("nessun caso difficile nell'estratto del giorno")
    email_levels = {k for k in levels if k.startswith("sollecito") or k == "preavviso"}
    if len(email_levels) < 2 or not any(k.startswith("sollecito") for k in levels):
        problems.append(f"solleciti del giorno troppo pochi per il copione: {dict(levels)}")
    if problems:
        raise DemoNotReady("; ".join(problems))
    return {"overview": ov, "over60": over60, "queue": queue, "levels": levels, "cases": cases}


def demo_password(path: Path = ACCESS) -> str:
    """La password della demo: quella già scritta nel file, o una nuova (e il file)."""
    if path.exists():
        found = re.search(r"^Password:\s*(\S+)", path.read_text(encoding="utf-8"), re.M)
        if found:
            return found.group(1)
    password = secrets.token_urlsafe(12)
    email = DEMO_USER[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Accesso alla demo (solo su questo computer, database sollecito_demo)\n\n"
                    f"Indirizzo:  {ADDRESS}\nEmail:      {email}\nPassword: {password}\n",
                    encoding="utf-8")  # fmt: skip
    path.chmod(0o600)
    return password


def add_demo_user(session: Session, tenant: Tenant) -> str:
    """L'utente con cui si fa la demo nell'interfaccia web (il database è appena rifatto)."""
    email, name, role = DEMO_USER
    auth.add_user(session, tenant, email, name, role, demo_password())
    return email


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Demo della Fase 12 (copione in docs/DEMO.md)")
    parser.add_argument("--giorno", type=date.fromisoformat, default=DAY)
    parser.add_argument("--tieni-mailpit", action="store_true",
                        help="non svuotare Mailpit (di norma si svuota)")  # fmt: skip
    args = parser.parse_args(argv)
    day = args.giorno
    check_mailpit(empty=not args.tieni_mailpit)
    keep_from = day - timedelta(days=KEEP_DAYS)
    closed = []

    def operator(session: Session, tenant: Tenant) -> None:
        closed.append(resolve_backlog(session, tenant, keep_from))
        print(f"   operatore simulato: {closed[0]} movimenti arretrati chiusi "
              f"(prima del {keep_from:%d/%m})")  # fmt: skip
        # Chiusi gli arretrati, i movimenti rimasti in coda si riprovano (come farebbe il giro
        # del giorno dopo): un incasso ambiguo per colpa di un arretrato ora può essere certo.
        run = reconcile(session, load_tenant_config("lorvani"), tenant)
        print(f"   riconciliazione ripetuta: {run.processed - run.unchanged} esiti cambiati")

    daily_files = prepare_day(day, before_engine=operator)

    cfg = load_tenant_config("lorvani")
    with Session(create_engine(demo_url())) as session:
        tenant = session.execute(select(Tenant).where(Tenant.slug == cfg.slug)).scalar_one()
        info = check_day(session, cfg, tenant, day)
        queue = [
            f"     {tx.booking_date:%d/%m}  {tx.amount} EUR  {(tx.description or '')[:45]}"
            f"  — {res.reason or res.rule}"
            for tx, res in info["queue"]
        ]
        session.rollback()
        email = add_demo_user(session, tenant)
        session.commit()
    ov = info["overview"]
    pct = round(100 * info["over60"] / ov.overdue) if ov.overdue else 0
    print(f"\n5. Controlli del giorno superati. Numeri da dire ({day:%d/%m/%Y}):")
    print(f"   scaduto {_meur(ov.overdue)}, {pct}% da oltre 60 giorni, {ov.customers_overdue} "
          f"clienti; DSO {ov.dso} giorni, ritardo medio {ov.days_late} giorni")  # fmt: skip
    print("   coda di riconciliazione prima dell'estratto del giorno: "
          + ("\n".join(["", *queue]) if queue else "vuota"))  # fmt: skip
    print(f"   casi difficili nell'estratto del giorno: {dict(info['cases'])}")
    print(f"   azioni che il motore proporrà: {dict(info['levels'])}")
    print(f"\nPronto. Estratti conto del {day:%d/%m/%Y} da caricare in Incassi › «Carica estratto "
          "conto»:")  # fmt: skip
    for path, n in daily_files:
        print(f"   {path.relative_to(ROOT)}  ({n} movimenti)")
    print("\nAvvio dell'interfaccia (Mailpit acceso per invio e risposte), poi docs/DEMO.md:")
    print(f"   SOLLECITO_DB=demo SOLLECITO_OGGI={day.isoformat()} "
          "uv run uvicorn app.api.main:app --port 8000")  # fmt: skip
    print(f"   {ADDRESS} come {email} (password in {ACCESS.relative_to(ROOT)})")


def _meur(value: Decimal) -> str:
    return f"{value / Decimal(1_000_000):.2f} milioni di euro".replace(".", ",")


if __name__ == "__main__":
    main()
