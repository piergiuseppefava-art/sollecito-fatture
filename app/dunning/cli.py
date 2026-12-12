"""Comandi dei solleciti (motore di escalation).

uv run python -m app.dunning.cli esegui --tenant lorvani [--al AAAA-MM-GG]
uv run python -m app.dunning.cli azioni --tenant lorvani [--tutte]
uv run python -m app.dunning.cli pratiche --tenant lorvani
uv run python -m app.dunning.cli approva --tenant lorvani AZIONE
uv run python -m app.dunning.cli scarta --tenant lorvani AZIONE --motivo "..."
uv run python -m app.dunning.cli blocca --tenant lorvani CLIENTE --motivo "..."
    [--fattura NUMERO] [--fino AAAA-MM-GG] [--ragione dispute|agreement|excluded|other]
uv run python -m app.dunning.cli sblocca --tenant lorvani BLOCCO
uv run python -m app.dunning.cli promessa --tenant lorvani CLIENTE --data AAAA-MM-GG
    [--importo 1234,56] [--fonte phone|email|manual]
uv run python -m app.dunning.cli simula --tenant lorvani --dal AAAA-MM-GG --al AAAA-MM-GG
    [--commit]

CLIENTE è il codice del gestionale (es. C0017) o l'id. Chi decide: --utente (predefinito:
utente del sistema operativo). `esegui` lavora sulla data indicata (predefinita: oggi) e non
torna mai indietro. `simula` fa lavorare il motore giorno per giorno con un operatore
simulato che approva tutto; senza --commit alla fine annulla ogni modifica.
"""

import argparse
import getpass
import sys
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import clock
from app.config import ConfigError, load_tenant_config
from app.db import bind_tenant, get_session
from app.dunning import manual
from app.dunning.engine import REMINDER_LEVEL, DayResult, DunningError, run_day, simulate
from app.models import (
    Customer,
    DunningAction,
    DunningActionItem,
    DunningCase,
    Installment,
    Invoice,
    Tenant,
)
from app.models.enums import ActionStatus, CaseStatus


def _eur(value) -> str:
    return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def print_day(r: DayResult) -> None:
    if r.blocked:
        print(f"{r.day}: il motore oggi non lavora — {r.blocked}")
        return
    actions = ", ".join(f"{k} {v}" for k, v in sorted(r.actions.items())) or "nessuna"
    print(f"{r.day}: azioni {actions}; pratiche aperte {r.opened}, chiuse "
          f"{sum(r.closed.values())}; superate {r.superseded}")  # fmt: skip
    if r.promises:
        print("  promesse: " + ", ".join(f"{k} {v}" for k, v in r.promises.items()))


def print_actions(session, tenant, show_all: bool) -> None:
    query = (
        select(DunningAction, Customer.erp_code, Customer.legal_name)
        .join(Customer, Customer.id == DunningAction.customer_id)
        .where(DunningAction.tenant_id == tenant.id)
        .order_by(DunningAction.planned_on, DunningAction.id)
    )
    if not show_all:
        query = query.where(DunningAction.status == ActionStatus.PENDING_APPROVAL)
    rows = session.execute(query).all()
    print(f"Azioni{' (tutte)' if show_all else ' da approvare'}: {len(rows)}")
    for a, code, name in rows:
        how = a.channel or f"attività per {a.assign_to}"
        print(f"\n[{a.status}] azione {a.id}  {a.planned_on}  {a.level}"
              f"{' (ripetuto)' if a.repeat else ''}  {how}  {_eur(a.total)} EUR")  # fmt: skip
        print(f"  cliente: {code or '-'} {name}")
        if a.issues:
            print(f"  problemi: {', '.join(a.issues)}")
        if a.decision_note:
            print(f"  nota: {a.decision_note}")
        items = session.execute(
            select(DunningActionItem, Invoice.number, Installment.seq)
            .join(Installment, Installment.id == DunningActionItem.installment_id)
            .join(Invoice, Invoice.id == Installment.invoice_id)
            .where(DunningActionItem.tenant_id == tenant.id, DunningActionItem.action_id == a.id)
            .order_by(DunningActionItem.due_date)
        ).all()
        for it, number, seq in items:
            days = it.days_overdue
            when = f"{days} giorni di ritardo" if days >= 0 else f"scade tra {-days} giorni"
            print(f"  fattura {number} rata {seq}: scadenza {it.due_date}, "
                  f"residuo {_eur(it.residual)} EUR, {when}")  # fmt: skip


def print_cases(session, tenant) -> None:
    rows = session.execute(
        select(DunningCase, Customer.erp_code, Customer.legal_name)
        .join(Customer, Customer.id == DunningCase.customer_id)
        .where(DunningCase.tenant_id == tenant.id, DunningCase.status == CaseStatus.OPEN)
        .order_by(DunningCase.opened_on)
    ).all()
    print(f"Pratiche aperte: {len(rows)}")
    for case, code, name in rows:
        nxt = f"{case.next_action} dal {case.next_action_on}" if case.next_action else "-"
        print(f"  pratica {case.id}  {code or '-'} {name}: aperta il {case.opened_on}, "
              f"livello {case.current_level or '-'}, prossima azione {nxt}")  # fmt: skip


def print_simulation(results: list[DayResult]) -> None:
    actions: Counter = Counter()
    closed: Counter = Counter()
    for r in results:
        actions.update(r.actions)
        closed.update(r.closed)
    print(f"Giorni simulati: {len(results)} ({results[0].day} – {results[-1].day})")
    order = [REMINDER_LEVEL] + sorted(k for k in actions if k != REMINDER_LEVEL)
    print("Azioni: " + (", ".join(f"{k} {actions[k]}" for k in order if actions[k]) or "nessuna"))
    print(f"Pratiche aperte {sum(r.opened for r in results)}, chiuse "
          + (", ".join(f"{k} {v}" for k, v in closed.items()) or "0"))  # fmt: skip


def _amount(text: str | None) -> Decimal | None:
    if text is None:
        return None
    try:
        return Decimal(text.replace(".", "").replace(",", ".") if "," in text else text)
    except InvalidOperation as exc:
        raise DunningError(f"importo non valido: {text!r}") from exc


def main(argv: list[str] | None = None) -> None:  # noqa: C901  # un ramo per comando
    parser = argparse.ArgumentParser(description="Solleciti: motore di escalation")
    sub = parser.add_subparsers(dest="command", required=True)
    names = ("esegui", "azioni", "pratiche", "approva", "scarta", "blocca", "sblocca", "promessa",
             "simula")  # fmt: skip
    for name in names:
        p = sub.add_parser(name)
        p.add_argument("--tenant", required=True)
        p.add_argument("--utente", default=getpass.getuser())
        p.add_argument("--oggi", type=date.fromisoformat, default=None, help=argparse.SUPPRESS)
        if name == "esegui":
            p.add_argument("--al", type=date.fromisoformat, default=None)
        if name == "azioni":
            p.add_argument("--tutte", action="store_true")
        if name in ("approva", "scarta"):
            p.add_argument("azione", type=int)
        if name in ("scarta", "blocca"):
            p.add_argument("--motivo", required=True)
        if name in ("blocca", "promessa"):
            p.add_argument("cliente")
        if name == "blocca":
            p.add_argument("--fattura")
            p.add_argument("--fino", type=date.fromisoformat)
            p.add_argument("--ragione", default="other")
        if name == "sblocca":
            p.add_argument("blocco", type=int)
        if name == "promessa":
            p.add_argument("--data", type=date.fromisoformat, required=True)
            p.add_argument("--importo")
            p.add_argument("--fonte", default="phone")
        if name == "simula":
            p.add_argument("--dal", type=date.fromisoformat, required=True)
            p.add_argument("--al", type=date.fromisoformat, required=True)
            p.add_argument("--commit", action="store_true")
    args = parser.parse_args(argv)
    try:
        cfg = load_tenant_config(args.tenant)
    except ConfigError as exc:
        sys.exit(f"Configurazione: {exc}")
    today = args.oggi or clock.today()
    session = get_session()
    try:
        tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
        if tenant is None:
            sys.exit(f"Azienda {cfg.slug} non presente: importare prima i dati")
        bind_tenant(session, tenant.id)
        cmd = args.command
        if cmd == "azioni":
            print_actions(session, tenant, args.tutte)
            return
        if cmd == "pratiche":
            print_cases(session, tenant)
            return
        if cmd == "simula":
            print_simulation(simulate(session, cfg, tenant, args.dal, args.al))
            if args.commit:
                session.commit()
                print("Salvato nel database")
            else:
                session.rollback()
                print("Simulazione annullata (usare --commit per salvarla)")
            return
        if cmd == "esegui":
            print_day(run_day(session, cfg, tenant, args.al or today))
        elif cmd == "approva":
            action = manual.find_action(session, tenant, args.azione)
            manual.approve(session, tenant, action, args.utente, today)
            print(f"Azione {action.id} approvata ({action.level})")
        elif cmd == "scarta":
            action = manual.find_action(session, tenant, args.azione)
            manual.discard(session, tenant, cfg, action, args.utente, args.motivo, today)
            print(f"Azione {action.id} scartata: riproposta non prima del {action.retry_after}")
        elif cmd == "blocca":
            customer = manual.find_customer(session, tenant, args.cliente)
            hold = manual.block(session, tenant, customer, args.utente, args.motivo, on=today,
                                reason=args.ragione, invoice_number=args.fattura,
                                until=args.fino)  # fmt: skip
            print(f"Blocco {hold.id} creato")
        elif cmd == "sblocca":
            manual.release(session, tenant, args.blocco, args.utente, on=today)
            print(f"Blocco {args.blocco} revocato")
        elif cmd == "promessa":
            customer = manual.find_customer(session, tenant, args.cliente)
            row = manual.promise(session, tenant, customer, args.utente, args.data, on=today,
                                 amount=_amount(args.importo), source=args.fonte,
                                 cfg=cfg)  # fmt: skip
            print(f"Promessa {row.id} registrata: sollecito sospeso fino al {row.promised_date}")
        session.commit()
    except DunningError as exc:
        session.rollback()
        sys.exit(f"Errore: {exc}")
    except IntegrityError as exc:
        session.rollback()
        sys.exit(f"Rifiutato dal database: {exc.orig}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
