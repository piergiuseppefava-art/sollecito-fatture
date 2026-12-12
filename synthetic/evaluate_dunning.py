"""Simulazione dei solleciti giorno per giorno, confrontata con il file di verità.

uv run python -m synthetic.evaluate_dunning data/synthetic/seed-42 [--tenant lorvani]
    [--importa] [--test-db] [--dal AAAA-MM-GG] [--al AAAA-MM-GG] [--dettagli]

Fa lavorare il motore (`app.dunning.engine.simulate`) su ogni giorno del periodo, con un
operatore simulato che approva subito ogni azione. Tutto avviene in una transazione che
alla fine viene annullata: il database resta com'era.
--importa: importa prima il dataset (anagrafica, fatture, estratti, scadenzario,
riconciliazione) nella stessa transazione; utile con --test-db, su un database vuoto.

Il codice dell'applicazione non legge mai la verità: lo fa solo questo script.

Misure:
- sollecito ingiustificato: nessuna rata citata era davvero scaduta e non pagata (secondo la
  verità) con l'estratto conto disponibile quel giorno, per almeno la soglia minima.
  Deve essere zero;
- pagato nel frattempo: la rata è stata pagata proprio nel giorno di ritardo dell'estratto;
- solleciti ai clienti puntuali, uno per uno, con i casi difficili delle rate citate;
- calendario: nessuna azione in pausa, nei giorni non d'invio o nei festivi;
- sequenza: livelli in ordine dentro ogni pratica, intervalli rispettati.
"""

import argparse
import csv
import json
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import TenantConfig, load_tenant_config, sync_tenant
from app.db import bind_tenant, get_engine
from app.dunning.engine import REMINDER_LEVEL, simulate
from app.models import (
    Customer,
    DunningAction,
    DunningActionItem,
    DunningCase,
    Installment,
    Invoice,
    Tenant,
)
from app.models.enums import ActionKind, ActionStatus
from app.receivables.calendar import get_calendar

ZERO = Decimal("0.00")
# Comportamenti abituali, non casi difficili.
BEHAVIOURS = {"", "cumulativo", "acconti"}


def _read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


@dataclass
class TruthInstallment:
    customer: str
    due: date
    amount: Decimal
    cases: set[str]
    # (data da cui conta, data dell'annullamento o None, importo)
    payments: list[tuple[date, date | None, Decimal]] = field(default_factory=list)

    def residual(self, on: date) -> Decimal:
        paid = sum(
            (a for start, end, a in self.payments if start <= on and (end is None or end > on)),
            ZERO,
        )
        return self.amount - paid


def load_truth(folder: Path) -> tuple[dict[tuple[str, int], TruthInstallment], dict[str, dict]]:
    truth = folder / "verita"
    profiles = {r["codice_cliente"]: r for r in _read(truth / "profili_clienti.csv")}
    rows = {
        (r["fattura_numero"], int(r["rata"])): TruthInstallment(
            customer=r["codice_cliente"],
            due=date.fromisoformat(r["scadenza"]),
            amount=Decimal(r["importo"]),
            cases={c for c in r["casi"].split("|") if c},
        )
        for r in _read(truth / "rate_al_riferimento.csv")
    }
    booked = {
        (m["conto"], m["riferimento"]): date.fromisoformat(m["data_contabile"])
        for m in _read(truth / "movimenti.csv")
    }
    for a in _read(truth / "allocazioni.csv"):
        key = (a["fattura_numero"], int(a["rata"]))
        if a["origine"] == "nota_credito":
            start = date.fromisoformat(a["nc_data"])
        else:
            start = booked[(a["conto"], a["riferimento"])]
        end = booked[(a["conto"], a["annullata_da"])] if a["stato"] == "annullata" else None
        rows[key].payments.append((start, end, Decimal(a["importo"])))
        rows[key].cases.update(c for c in a["casi"].split("|") if c)
    return rows, profiles


@dataclass
class Evaluation:
    days: int = 0
    seconds: float = 0.0
    actions: Counter = field(default_factory=Counter)  # per livello
    by_month: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    by_profile: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    customers_by_profile: dict[str, set] = field(default_factory=lambda: defaultdict(set))
    cases_closed: Counter = field(default_factory=Counter)
    cases_open: int = 0
    issues: Counter = field(default_factory=Counter)
    unjustified: list[str] = field(default_factory=list)
    paid_meanwhile: list[str] = field(default_factory=list)
    reminders_paid: int = 0
    punctual: list[str] = field(default_factory=list)
    punctual_without_cases: list[str] = field(default_factory=list)
    calendar_errors: list[str] = field(default_factory=list)
    sequence_errors: list[str] = field(default_factory=list)
    max_level_by_profile: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    decisions: Counter = field(default_factory=Counter)
    notices: Counter = field(default_factory=Counter)  # avvisi per tipo


def evaluate(  # noqa: C901  # misura sui dati sintetici
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    folder: Path,
    start: date,
    end: date,
    progress: bool = False,
) -> Evaluation:
    truth, profiles = load_truth(folder)
    ev = Evaluation()
    t0 = time.monotonic()

    def show(r):
        if r.day.day != 1:
            return
        if progress:
            print(f"  {r.day}…", file=sys.stderr)
        # Le tabelle dei solleciti crescono durante la simulazione, tutta in una transazione
        # (autovacuum non le vede): senza statistiche aggiornate il pianificatore sceglie
        # piani lentissimi.
        for table in ("dunning_cases", "dunning_actions", "dunning_action_items", "events"):
            session.execute(text(f"ANALYZE {table}"))

    results = simulate(session, cfg, tenant, start, end, progress=show)
    ev.seconds = time.monotonic() - t0
    ev.days = len(results)
    for r in results:
        ev.decisions.update(r.decisions)

    dc = cfg.dunning
    lag = timedelta(days=dc.bank_data_lag_days)
    cal = get_calendar("IT", cfg.scheduling.holidays_subdivision)
    codes = dict(
        session.execute(
            select(Customer.id, Customer.erp_code).where(Customer.tenant_id == tenant.id)
        ).all()
    )
    keys = {
        iid: (number, seq)
        for iid, number, seq in session.execute(
            select(Installment.id, Invoice.number, Installment.seq)
            .join(Invoice, Invoice.id == Installment.invoice_id)
            .where(Installment.tenant_id == tenant.id)
        )
    }
    items: dict[int, list[DunningActionItem]] = defaultdict(list)
    for it in session.scalars(
        select(DunningActionItem).where(DunningActionItem.tenant_id == tenant.id)
    ):
        items[it.action_id].append(it)
    actions = session.scalars(
        select(DunningAction)
        .where(DunningAction.tenant_id == tenant.id)
        .order_by(DunningAction.planned_on, DunningAction.id)
    ).all()

    order = {lv.level: i for i, lv in enumerate(dc.escalation)}
    per_case: dict[int, list[DunningAction]] = defaultdict(list)
    for a in actions:
        if a.status == ActionStatus.SUPERSEDED:
            continue
        code = codes[a.customer_id]
        profile = profiles[code]["profilo"]
        ev.actions[a.level] += 1
        ev.by_month[a.planned_on.strftime("%Y-%m")][a.level] += 1
        ev.by_profile[profile][a.level] += 1
        ev.issues.update(a.issues)
        if a.kind == ActionKind.NOTICE:
            # Avvisi (ringraziamento, conferma): nascono da un evento, non sono solleciti;
            # l'invio rispetterà il calendario (Fase 8).
            ev.notices[a.level] += 1
            continue
        if a.kind != ActionKind.REMINDER:
            ev.customers_by_profile[profile].add(code)
            ev.max_level_by_profile[profile][code] = max(
                ev.max_level_by_profile[profile][code], order[a.level] + 1
            )
            per_case[a.dunning_case_id].append(a)
        # calendario
        d = a.planned_on
        quiet = dc.in_quiet_period(d)
        holiday = dc.skip_holidays and not cal.is_business_day(d)
        wrong_day = a.kind != ActionKind.TASK and d.weekday() not in dc.send_days
        if quiet or holiday or wrong_day:
            ev.calendar_errors.append(f"{d} {code} {a.level}")

        rows = [(it, truth[keys[it.installment_id]]) for it in items[a.id]]
        known = sum((t.residual(d - lag) for _, t in rows), ZERO)
        if a.kind == ActionKind.REMINDER:
            if known <= 0:
                ev.reminders_paid += 1
            continue
        overdue_known = sum((t.residual(d - lag) for _, t in rows if t.due < d), ZERO)
        overdue_now = sum((t.residual(d) for _, t in rows if t.due < d), ZERO)
        cases = sorted({c for _, t in rows for c in t.cases} - BEHAVIOURS)
        line = (
            f"{d} {code} {a.level}{' (ripetuto)' if a.repeat else ''}: sistema "
            f"{a.total} EUR su {len(rows)} rate, verità {overdue_known} EUR"
            + (f" — casi: {', '.join(cases)}" if cases else "")
        )
        if overdue_known < dc.min_amount:
            ev.unjustified.append(line)
        elif overdue_now < dc.min_amount:
            ev.paid_meanwhile.append(line)
        if profile == "puntuale":
            ev.punctual.append(line)
            if not cases and not profiles[code]["casi"]:
                ev.punctual_without_cases.append(line)

    for case_id, acts in per_case.items():
        effective = [a for a in acts if a.status in (ActionStatus.APPROVED, ActionStatus.DONE)]
        for prev, cur in zip(effective, effective[1:], strict=False):
            code = codes[cur.customer_id]
            if order[cur.level] < order[prev.level]:
                ev.sequence_errors.append(f"pratica {case_id} {code}: {prev.level} -> {cur.level}")
            elif order[cur.level] > order[prev.level] + 1:
                ev.sequence_errors.append(
                    f"pratica {case_id} {code}: salto {prev.level} -> {cur.level}"
                )
            wait = dc.escalation[min(order[prev.level] + 1, len(dc.escalation) - 1)]
            if (cur.decided_on - prev.decided_on).days < (wait.days_after_previous or 0):
                ev.sequence_errors.append(
                    f"pratica {case_id} {code}: {cur.level} dopo "
                    f"{(cur.decided_on - prev.decided_on).days} giorni"
                )
    for case in session.scalars(select(DunningCase).where(DunningCase.tenant_id == tenant.id)):
        if case.outcome:
            ev.cases_closed[case.outcome] += 1
        else:
            ev.cases_open += 1
    return ev


def print_evaluation(ev: Evaluation, cfg: TenantConfig, details: bool) -> None:
    levels = [REMINDER_LEVEL] + [lv.level for lv in cfg.dunning.escalation]
    print(f"Giorni simulati: {ev.days} in {ev.seconds:.0f} s")
    print("Azioni per livello: " + ", ".join(f"{lv} {ev.actions[lv]}" for lv in levels))
    print(
        f"Pratiche: chiuse {sum(ev.cases_closed.values())} ("
        + ", ".join(f"{k} {v}" for k, v in sorted(ev.cases_closed.items()))
        + f"), aperte alla fine {ev.cases_open}"
    )
    if ev.notices:
        print("Avvisi: " + ", ".join(f"{k} {v}" for k, v in sorted(ev.notices.items())))
    if ev.issues:
        print("Azioni con problemi: " + ", ".join(f"{k} {v}" for k, v in ev.issues.items()))
    print("\nPer mese:")
    print("  mese     " + " ".join(f"{lv[:12]:>12}" for lv in levels))
    for month in sorted(ev.by_month):
        print(f"  {month}  " + " ".join(f"{ev.by_month[month][lv]:>12}" for lv in levels))
    print("\nPer profilo (clienti sollecitati / livello massimo raggiunto):")
    for profile in ("puntuale", "lieve", "cronico", "problematico"):
        c = ev.by_profile[profile]
        reached = Counter(ev.max_level_by_profile[profile].values())
        print(
            f"  {profile:<13} sollecitati {len(ev.customers_by_profile[profile]):>2}  "
            + ", ".join(f"{lv} {c[lv]}" for lv in levels)
            + "  | livello max: "
            + ", ".join(f"{levels[k]} {v}" for k, v in sorted(reached.items()))
        )
    print("\nDecisioni (clienti-giorno): " + ", ".join(
        f"{k} {v}" for k, v in ev.decisions.most_common()
    ))  # fmt: skip
    print(f"\nSolleciti ingiustificati: {len(ev.unjustified)} (deve essere 0)")
    for line in ev.unjustified:
        print(f"  {line}")
    print(f"Pagati nel giorno di ritardo dell'estratto: {len(ev.paid_meanwhile)}")
    for line in ev.paid_meanwhile if details else ev.paid_meanwhile[:10]:
        print(f"  {line}")
    print(f"Preavvisi a rate già pagate in anticipo: {ev.reminders_paid}")
    print(f"Errori di calendario: {len(ev.calendar_errors)} (deve essere 0)")
    for line in ev.calendar_errors[:20]:
        print(f"  {line}")
    print(f"Errori di sequenza: {len(ev.sequence_errors)} (deve essere 0)")
    for line in ev.sequence_errors[:20]:
        print(f"  {line}")
    print(
        f"\nSolleciti a clienti puntuali: {len(ev.punctual)}; senza casi difficili: "
        f"{len(ev.punctual_without_cases)} (deve essere 0)"
    )
    for line in ev.punctual:
        print(f"  {line}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Simulazione dei solleciti sulla verità")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--tenant", default="lorvani")
    parser.add_argument("--importa", action="store_true", help="importa prima il dataset")
    parser.add_argument("--test-db", action="store_true", help="usa TEST_DATABASE_URL")
    parser.add_argument("--dal", type=date.fromisoformat)
    parser.add_argument("--al", type=date.fromisoformat)
    parser.add_argument("--dettagli", action="store_true")
    args = parser.parse_args(argv)
    manifest = json.loads((args.folder / "manifest.json").read_text(encoding="utf-8"))
    start = args.dal or date.fromisoformat(manifest["params"]["start"])
    end = args.al or date.fromisoformat(manifest["reference_date"])
    cfg = load_tenant_config(args.tenant)

    connection = get_engine(test=args.test_db).connect()
    outer = connection.begin()
    # I commit interni (importazione) diventano savepoint: alla fine si annulla tutto.
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        if args.importa:
            from app.importers.cli import import_dataset

            tenant = sync_tenant(session, cfg)
            import_dataset(session, cfg, tenant, args.folder)
            # Statistiche aggiornate per il pianificatore: senza, dopo un'importazione
            # in blocco le interrogazioni dello scadenzario diventano lentissime.
            session.execute(text("ANALYZE"))
        else:
            tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
            if tenant is None:
                sys.exit(f"Azienda {cfg.slug} non presente: usare --importa")
        bind_tenant(session, tenant.id)
        if session.scalar(
            select(DunningAction.id).where(DunningAction.tenant_id == tenant.id).limit(1)
        ):
            sys.exit("Ci sono già azioni di sollecito nel database: la simulazione parte da zero")
        ev = evaluate(session, cfg, tenant, args.folder, start, end, progress=True)
        print_evaluation(ev, cfg, args.dettagli)
    finally:
        session.close()
        outer.rollback()
        connection.close()


if __name__ == "__main__":
    main()
