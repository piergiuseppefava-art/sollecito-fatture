"""Comandi delle risposte dei clienti (Fase 9).

uv run python -m app.replies.cli classifica --tenant lorvani [--al AAAA-MM-GG]
uv run python -m app.replies.cli coda --tenant lorvani
uv run python -m app.replies.cli mostra --tenant lorvani MESSAGGIO
uv run python -m app.replies.cli chiudi --tenant lorvani MESSAGGIO [--nota "..."]
uv run python -m app.replies.cli riclassifica --tenant lorvani MESSAGGIO
uv run python -m app.replies.cli collega --tenant lorvani MESSAGGIO CLIENTE
uv run python -m app.replies.cli contatto conferma|rifiuta --tenant lorvani MESSAGGIO
uv run python -m app.replies.cli referente --tenant lorvani MESSAGGIO [--ruolo administration]

`classifica` chiama Claude sulle risposte arrivate e applica le azioni (blocchi, promesse,
invio di documenti in approvazione, inoltro delle contestazioni); `ricevi` e il webhook lo
fanno da soli se `replies.enabled`. `coda` elenca le risposte che aspettano una persona,
con cosa fare; `chiudi` le toglie dalla coda quando sono state gestite. `collega` assegna a
un cliente una risposta di un mittente sconosciuto e la rimette da classificare.
Con SOLLECITO_DB=demo lavorano sul database della demo.
"""

import argparse
import getpass
import sys
from collections import Counter
from datetime import date

from sqlalchemy import select

from app import clock
from app.config import ConfigError, load_tenant_config
from app.db import bind_tenant, get_session
from app.dunning.engine import DunningError
from app.dunning.manual import find_customer
from app.models import Customer, Message, Tenant
from app.replies.actions import classifier_from_config, classify_pending
from app.replies.manual import (
    ReplyError,
    add_sender_as_contact,
    close_reply,
    confirm_contact,
    link_reply,
    reject_contact,
    reset_reply,
    review_queue,
)
from app.sending.transport import sender_from_env


def print_results(results) -> None:
    print(f"Risposte classificate: {len(results)}")
    for (category, status), n in sorted(Counter(
            (r.category or "non classificata", r.status) for r in results).items()):  # fmt: skip
        print(f"  {category:<22} {status:<11} {n}")
    for r in results:
        if r.actions or r.todo:
            print(f"  risposta {r.message_id} ({r.category or '-'}):")
            for a in r.actions:
                print(f"      fatto: {a}")
            for t in r.todo:
                print(f"      da fare: {t}")


def show(session, msg: Message) -> None:
    data = msg.classification_data or {}
    customer = session.get(Customer, msg.customer_id) if msg.customer_id else None
    print(f"Risposta {msg.id}  stato {msg.status}")
    print(f"Da:        {msg.from_address}")
    print(f"Cliente:   {customer.legal_name if customer else '(non collegata)'}"
          + (f"  pratica {msg.dunning_case_id}" if msg.dunning_case_id else ""))  # fmt: skip
    print(f"Oggetto:   {msg.subject}")
    print(f"Categoria: {msg.classification or '-'}  confidenza {msg.classification_confidence}"
          f"  altre: {', '.join(data.get('altre_categorie') or []) or '-'}")  # fmt: skip
    for key, label in (
        ("riassunto", "Riassunto"),
        ("data_promessa", "Data promessa"),
        ("importo_promesso", "Importo"),
        ("nuovo_contatto", "Nuovo contatto"),
    ):
        if data.get(key):
            print(f"{label + ':':<14} {data[key]}")  # fmt: skip
    if data.get("fatture"):
        print(f"Fatture:       {', '.join(data['fatture'])}")
    for a in data.get("azioni") or []:
        print(f"  fatto:   {a}")
    for t in data.get("da_fare") or []:
        print(f"  da fare: {t}")
    for m in data.get("motivi") or []:
        print(f"  nota:    {m}")
    print("\nTesto del cliente (dato non fidato, riportato com'è):")
    print("-" * 60)
    print(msg.body_text or "")


def main(argv: list[str] | None = None) -> None:  # noqa: C901  # un ramo per comando
    parser = argparse.ArgumentParser(description="Risposte dei clienti: classificazione e coda")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("classifica", "coda", "mostra", "chiudi", "riclassifica", "collega",
                 "contatto", "referente"):  # fmt: skip
        p = sub.add_parser(name)
        if name == "contatto":
            p.add_argument("scelta", choices=["conferma", "rifiuta"])
        p.add_argument("--tenant", required=True)
        p.add_argument("--utente", default=getpass.getuser())
        if name == "classifica":
            p.add_argument("--al", type=date.fromisoformat, default=None,
                           help="data di lavoro (predefinita: oggi)")  # fmt: skip
        if name in ("mostra", "chiudi", "riclassifica", "collega", "contatto", "referente"):
            p.add_argument("messaggio", type=int)
        if name == "chiudi":
            p.add_argument("--nota", default="")
        if name == "collega":
            p.add_argument("cliente", help="codice gestionale o id del cliente")
        if name == "referente":
            p.add_argument("--ruolo", choices=["other", "administration"], default="other",
                           help="administration: riceve anche i solleciti")  # fmt: skip
        if name == "contatto":
            p.add_argument("--tieni-mittente", action="store_true",
                           help="non disattivare il referente che ha risposto")  # fmt: skip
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
        cmd, who = args.command, args.utente
        if cmd == "classifica":
            classifier = classifier_from_config(cfg)
            if classifier is None:
                sys.exit("Classificazione spenta (replies.enabled nella configurazione)")
            results = classify_pending(session, cfg, tenant, classifier,
                                       args.al or clock.today(), sender_from_env())  # fmt: skip
            session.commit()
            print_results(results)
            return
        if cmd == "coda":
            queue = review_queue(session, tenant)
            print(f"Risposte in coda: {len(queue)}")
            for msg in queue:
                data = msg.classification_data or {}
                print(f"  {msg.id:>5}  {msg.classification or '-':<20} {msg.from_address}")
                for t in data.get("da_fare") or []:
                    print(f"         da fare: {t}")
            return
        msg = session.get(Message, args.messaggio)
        if msg is None or msg.tenant_id != tenant.id:
            sys.exit(f"Risposta {args.messaggio} non trovata")
        if cmd == "mostra":
            show(session, msg)
            return
        if cmd == "chiudi":
            close_reply(session, tenant, msg.id, who, args.nota)
            print(f"Risposta {msg.id} gestita")
        elif cmd == "riclassifica":
            reset_reply(session, tenant, msg.id, who)
            print(f"Risposta {msg.id} da classificare di nuovo: `classifica`")
        elif cmd == "collega":
            customer = find_customer(session, tenant, args.cliente)
            link_reply(session, tenant, msg.id, customer, who)
            print(f"Risposta {msg.id} collegata a {customer.legal_name}: `classifica`")
        elif cmd == "referente":
            contact = add_sender_as_contact(session, tenant, msg.id, who, args.ruolo)
            print(f"Referente aggiunto: {contact.email} ({contact.role}); "
                  "`riclassifica` per farla agire")  # fmt: skip
        elif args.scelta == "conferma":
            contact = confirm_contact(session, tenant, msg.id, who, not args.tieni_mittente)
            print(f"Nuovo referente amministrativo: {contact.email}")
        else:
            reject_contact(session, tenant, msg.id, who)
            print("Proposta di contatto rifiutata")
        session.commit()
    except (ReplyError, DunningError) as exc:
        session.rollback()
        sys.exit(f"Errore: {exc}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
