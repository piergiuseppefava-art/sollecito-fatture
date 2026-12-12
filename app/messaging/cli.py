"""Comandi dei messaggi: testi, invio, ricezione.

uv run python -m app.messaging.cli genera --tenant lorvani
uv run python -m app.messaging.cli mostra --tenant lorvani AZIONE [--html]
uv run python -m app.messaging.cli invia --tenant lorvani [--oggi AAAA-MM-GG]
uv run python -m app.messaging.cli ricevi --tenant lorvani [--oggi AAAA-MM-GG]
uv run python -m app.messaging.cli simula-risposta --tenant lorvani MESSAGGIO --testo "..."
    [--da indirizzo] [--senza-riferimenti]
uv run python -m app.messaging.cli esporta-pec --tenant lorvani AZIONE --file lettera.pdf
uv run python -m app.messaging.cli segna-inviata --tenant lorvani AZIONE
uv run python -m app.messaging.cli verifica-invio --tenant lorvani MESSAGGIO --partito|--non-partito
uv run python -m app.messaging.cli sospendi-invii|riprendi-invii --tenant lorvani [--motivo ...]
uv run python -m app.messaging.cli esiti --tenant lorvani [--oggi AAAA-MM-GG]

`genera` compone in bozza i messaggi delle azioni in attesa di approvazione o approvate che
non ne hanno ancora uno (le attività hanno una scheda, non un messaggio). `mostra` stampa il
messaggio di un'azione, o la scheda di un'attività. `invia` ricontrolla e invia a Mailpit i
messaggi approvati. `ricevi` legge da Mailpit le risposte non ancora registrate (in
alternativa al webhook) e, se `replies.enabled`, le classifica (Fase 9).
`simula-risposta` manda a Mailpit una risposta "del cliente" a un
messaggio inviato. `esiti` legge dal servizio reale (Brevo) consegne, rimbalzi e reclami e
ne applica gli effetti (`app/sending/delivery.py`). Con SOLLECITO_DB=demo lavorano sul database
della demo.
"""

import argparse
import getpass
import sys
from collections import Counter
from datetime import date
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

from sqlalchemy import select

from app import clock
from app.config import ConfigError, load_tenant_config
from app.db import bind_tenant, get_session
from app.messaging.compose import ComposeError, Composer, task_sheet
from app.messaging.opening import opening_from_config
from app.messaging.pdf import letter_pdf
from app.models import DunningAction, Message, Tenant
from app.models.enums import ActionKind, ActionStatus, MessageStatus
from app.replies.inbound import sync_mailpit
from app.sending.dispatcher import (
    Outbox,
    mark_sent_manually,
    pause_sending,
    resolve_sending,
    resume_sending,
)
from app.sending.transport import SendError, mailpit_sender, sender_from_env


def pending_actions(session, tenant) -> list[DunningAction]:
    return list(
        session.scalars(
            select(DunningAction)
            .where(
                DunningAction.tenant_id == tenant.id,
                DunningAction.kind != ActionKind.TASK,
                DunningAction.message_id.is_(None),
                DunningAction.status.in_([ActionStatus.PENDING_APPROVAL, ActionStatus.APPROVED]),
            )
            .order_by(DunningAction.planned_on, DunningAction.id)
        )
    )


def generate(session, cfg, tenant, composer: Composer | None = None):
    composer = composer or Composer(session, cfg, tenant, opening=opening_from_config(cfg))
    done: Counter = Counter()
    errors: list[str] = []
    for action in pending_actions(session, tenant):
        try:
            with session.begin_nested():
                msg = composer.compose(action)
        except (ComposeError, ConfigError) as exc:
            errors.append(str(exc))
            continue
        done[(msg.generation["modello"], msg.generation["lingua"], msg.generation["apertura"])] += 1
    return done, errors


def print_message(msg: Message, html: bool) -> None:
    print(f"Da:        {msg.from_address}")
    print(f"A:         {', '.join(msg.to_addresses) or '(nessun destinatario)'}")
    if msg.cc_addresses:
        print(f"Cc:        {', '.join(msg.cc_addresses)}")
    print(f"Rispondi:  {msg.reply_to}")
    print(f"Oggetto:   {msg.subject}")
    if msg.attachments:
        print("Allegati:  " + ", ".join(a["fattura"] for a in msg.attachments))
    print(f"Stato:     {msg.status}  ({msg.channel}, apertura {msg.generation['apertura']})")
    print()
    print(msg.body_html if html else msg.body_text)


def main(argv: list[str] | None = None) -> None:  # noqa: C901  # un ramo per comando
    parser = argparse.ArgumentParser(description="Messaggi: testi, invio, ricezione")
    sub = parser.add_subparsers(dest="command", required=True)
    names = ("genera", "mostra", "invia", "ricevi", "simula-risposta", "esporta-pec",
             "segna-inviata", "verifica-invio", "sospendi-invii", "riprendi-invii",
             "esiti")  # fmt: skip
    for name in names:
        p = sub.add_parser(name)
        p.add_argument("--tenant", required=True)
        p.add_argument("--utente", default=getpass.getuser())
        if name in ("mostra", "esporta-pec", "segna-inviata"):
            p.add_argument("azione", type=int)
        if name == "mostra":
            p.add_argument("--html", action="store_true")
        if name in ("invia", "ricevi", "esiti"):
            p.add_argument("--oggi", type=date.fromisoformat, default=None)
        if name == "invia":
            p.add_argument(
                "--conferma-volume",
                action="store_true",
                help="invia anche oltre il limite di sicurezza (lo conferma --utente)",
            )
        if name == "sospendi-invii":
            p.add_argument("--motivo", required=True)
        if name == "simula-risposta":
            p.add_argument("messaggio", type=int, help="id del messaggio inviato")
            p.add_argument("--testo", required=True)
            p.add_argument("--da", default=None, help="mittente (predefinito: il destinatario)")
            p.add_argument(
                "--senza-riferimenti",
                action="store_true",
                help="risposta a un indirizzo generico, senza In-Reply-To",
            )
        if name == "esporta-pec":
            p.add_argument("--file", type=Path, required=True)
        if name == "verifica-invio":
            p.add_argument("messaggio", type=int, help="id del messaggio rimasto «in invio»")
            esito = p.add_mutually_exclusive_group(required=True)
            esito.add_argument("--partito", dest="partito", action="store_true")
            esito.add_argument("--non-partito", dest="partito", action="store_false")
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
        cmd = args.command
        if cmd == "genera":
            done, errors = generate(session, cfg, tenant)
            session.commit()
            print(f"Messaggi generati: {sum(done.values())}")
            for (template, lang, source), n in sorted(done.items()):
                print(f"  {template:<18} {lang}  apertura {source:<6} {n}")
            if errors:
                print(f"Non generati (controlli falliti): {len(errors)}")
                for e in errors:
                    print(f"  {e}")
            return
        if cmd == "verifica-invio":
            msg = resolve_sending(session, tenant, args.messaggio, args.utente,
                                  sent=args.partito, on=clock.today())  # fmt: skip
            session.commit()
            outcome = (
                "registrato come inviato"
                if args.partito
                else "torna da inviare (parte al prossimo invio, dopo i controlli)"
            )
            print(f"Messaggio {msg.id}: {outcome}")
            return
        if cmd in ("sospendi-invii", "riprendi-invii"):
            if cmd == "sospendi-invii":
                pause_sending(session, tenant, args.utente, args.motivo, clock.today())
            else:
                resume_sending(session, tenant, args.utente, clock.today())
            session.commit()
            print("Invii sospesi" if cmd == "sospendi-invii" else "Invii ripresi")
            return
        if cmd == "invia":
            result = Outbox(session, cfg, tenant, sender_from_env()).dispatch(
                args.oggi or clock.today(),
                confirmed_by=args.utente if args.conferma_volume else None,
            )
            session.commit()
            print_dispatch(result)
            return
        if cmd == "esiti":
            from app.sending.delivery import sync_delivery

            result = sync_delivery(session, cfg, tenant, args.oggi or clock.today())
            session.commit()
            if result is None:
                print("Nessun esito da leggere: questa azienda, qui, invia a Mailpit")
                return
            print_delivery(result)
            return
        if cmd == "ricevi":
            sender = sender_from_env()
            print_received(receive_from_mailpit(session, sender))
            session.commit()
            if cfg.replies.enabled:  # Fase 9: classificazione e azioni
                from app.replies.actions import classify_all
                from app.replies.cli import print_results

                print_results(classify_all(session, args.oggi or clock.today(), sender))
                session.commit()
            return
        if cmd == "simula-risposta":
            msg = session.get(Message, args.messaggio)
            delivered = (MessageStatus.SENT, MessageStatus.DELIVERED)
            if msg is None or msg.tenant_id != tenant.id or msg.status not in delivered:
                sys.exit(f"Messaggio {args.messaggio} non trovato o non inviato")
            mailpit_sender().send(simulated_reply(cfg, msg, args.testo, args.da,
                                                  args.senza_riferimenti))  # fmt: skip
            print("Risposta inviata a Mailpit: `ricevi` (o il webhook) la registra")
            return
        action = session.scalar(
            select(DunningAction).where(
                DunningAction.tenant_id == tenant.id, DunningAction.id == args.azione
            )
        )
        if action is None:
            sys.exit(f"Azione {args.azione} non trovata")
        if cmd == "esporta-pec":
            if action.channel != "pec" or action.message_id is None:
                sys.exit("Serve una messa in mora (PEC) con il messaggio generato")
            msg = session.get(Message, action.message_id)
            args.file.write_bytes(letter_pdf(msg.subject, msg.body_text))
            print(f"Lettera scritta in {args.file}: inviarla via PEC a "
                  f"{', '.join(msg.to_addresses) or '(PEC mancante)'} con le fatture, "
                  "poi `segna-inviata`")  # fmt: skip
            return
        if cmd == "segna-inviata":
            mark_sent_manually(session, tenant, action, args.utente, clock.today())
            session.commit()
            print(f"Azione {action.id} registrata come inviata")
            return
        if action.kind == ActionKind.TASK:
            print(task_sheet(session, cfg, tenant, action))
        elif action.message_id is None:
            sys.exit("Messaggio non ancora generato: usare `genera`")
        else:
            print_message(session.get(Message, action.message_id), args.html)
    except (ComposeError, ConfigError, SendError) as exc:
        session.rollback()
        sys.exit(f"Errore: {exc}")
    finally:
        session.close()


def print_delivery(r) -> None:
    print("Esiti letti: " + (", ".join(f"{k} {n}" for k, n in sorted(r.counts.items()))
                             or "nessuno nuovo")
          + (f"; non collegati {r.unmatched}" if r.unmatched else ""))  # fmt: skip
    if r.unreadable:
        print(f"Messaggi della coda non riconosciuti: {r.unreadable} (restano in coda; dopo "
              "5 letture vanno nella coda degli scartati)")  # fmt: skip
    if r.bounced:
        print(f"Respinti: messaggi {', '.join(map(str, r.bounced))}")
    if r.deactivated:
        print(f"Referenti disattivati (indirizzo inesistente): {', '.join(r.deactivated)}")
    if r.contact_missing:
        print(f"Clienti rimasti senza email: {', '.join(map(str, r.contact_missing))}")
    if r.complaints:
        print(f"Bloccati per segnalazione come spam: clienti "
              f"{', '.join(map(str, r.complaints))}")  # fmt: skip
    for a in r.alarms:
        print(f"ALLARME: {a}")


def print_dispatch(r) -> None:
    if r.error:
        print(f"Invio interrotto: {r.error}")
    if r.unverified:
        print(f"Da verificare (invio interrotto, non si rimandano da soli): "
              f"{', '.join(str(m.id) for m in r.unverified)} — `verifica-invio`")  # fmt: skip
    if r.returned:
        print(f"Tornate in approvazione (ferme troppo a lungo): {r.returned}")
    if r.not_allowed:
        print(f"Oggi ({r.day}) non si invia: {r.not_allowed}")
    if r.volume_blocked:
        print("  se il volume è giusto: `invia --conferma-volume` (registra chi conferma)")
    print(f"Inviati: {sum(r.sent.values())}"
          + (" (" + ", ".join(f"{k} {v}" for k, v in sorted(r.sent.items())) + ")"
             if r.sent else ""))  # fmt: skip
    for reason, n in sorted(r.superseded.items()):
        print(f"  non inviati, superati: {reason} — {n}")
    for reason, n in sorted(r.skipped.items()):
        print(f"  non inviati: {reason} — {n}")


def receive_from_mailpit(session, sender) -> Counter:
    """Legge da Mailpit le risposte non ancora registrate (idempotente)."""
    return sync_mailpit(session, sender)


def print_received(results: Counter) -> None:
    if not results:
        print("Nessuna risposta in Mailpit")
    for (outcome, how), n in sorted(results.items()):
        print(f"  {outcome:<10} {how:<40} {n}")


def simulated_reply(cfg, msg: Message, text: str, from_address: str | None,
                    no_refs: bool) -> EmailMessage:  # fmt: skip
    """Risposta "del cliente" a un nostro messaggio, per provare la ricezione."""
    email = EmailMessage()
    email["From"] = from_address or (msg.to_addresses[0] if msg.to_addresses else "x@y.example")
    email["To"] = f"amministrazione@{cfg.messaging.reply_domain}" if no_refs else msg.reply_to
    email["Subject"] = f"Re: {msg.subject}"
    email["Message-ID"] = make_msgid(domain="cliente.example")
    if not no_refs and msg.internet_message_id:
        email["In-Reply-To"] = f"<{msg.internet_message_id}>"
        email["References"] = f"<{msg.internet_message_id}>"
    email.set_content(text)
    return email


if __name__ == "__main__":
    main()
