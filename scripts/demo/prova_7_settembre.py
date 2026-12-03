"""Prova a vuoto della demo della Fase 12: il copione di docs/DEMO.md, passo per passo.

    mailpit                                   # in un altro terminale
    uv run python -m scripts.demo.giornata_7_settembre      # prepara la demo al 6 settembre 2026
    uv run python -m scripts.demo.prova_7_settembre  # 2 chiamate a Claude (classificazione)

Apre le pagine della dashboard come un utente (`streamlit.testing`, senza browser), fa i
clic del copione e controlla che succeda quello che il copione dice: panoramica; estratto del
giorno abbinato quasi tutto da solo (acconti, RiBa insoluta, insoluto recuperato); la sola
proposta incerta confermata con un clic; solleciti approvati e inviati; una promessa che
sospende il sollecito fino alla data detta dal cliente; una contestazione che blocca la
fattura e arriva al commerciale (in Mailpit); stima. Legge il database solo per scegliere a
quali messaggi rispondere e per i controlli finali. Si ferma al primo errore.
"""

import json
import os
import sys
import urllib.request
from datetime import date

os.environ["SOLLECITO_DB"] = "demo"
os.environ.setdefault("SOLLECITO_OGGI", "2026-09-07")

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.models import (  # noqa: E402
    BankTransaction,
    Customer,
    DunningAction,
    Hold,
    Message,
    Promise,
    ReconciliationResult,
)
from app.models.enums import ActionKind, MessageStatus  # noqa: E402
from dashboard.views.simulatore import promise_day  # noqa: E402
from scripts.demo.posta_12_marzo import ROOT, demo_url  # noqa: E402
from scripts.demo.prova_12_marzo import click, kpis, page, report  # noqa: E402

MAILPIT = "http://127.0.0.1:8025/api/v1/messages?limit=200"


def fail(text: str) -> None:
    sys.exit(f"NON VA: {text}")


def reply(msg_id: int, example: str) -> None:
    at = page("simulatore")
    next(s for s in at.selectbox if s.label == "Rispondi al messaggio").set_value(msg_id).run()
    next(s for s in at.selectbox if s.label == "Esempio").set_value(example).run()
    print(f"   {example}: «{at.text_area[0].value.splitlines()[0]}»")
    click(at, "Invia la risposta")


def main() -> None:
    day = date.fromisoformat(os.environ["SOLLECITO_OGGI"])
    engine = create_engine(demo_url())

    print("1. Panoramica")
    at = page("panoramica")
    report(at)
    for label, value in kpis(at)[:5]:
        print(f"   {label}: {value}")

    print(f"2. Estratto conto del {day:%d/%m/%Y}")
    at = page("giornata")
    files = sorted((ROOT / "data" / "demo" / "estratti").glob(f"*_{day}.csv"))
    if not files:
        fail("nessun estratto del giorno: lanciare prima scripts.demo.giornata_7_settembre")
    for f in files:
        at.file_uploader[0].upload(f.name, f.read_bytes(), "text/csv")
    click(at, "Importa e riconcilia")

    print("3. Coda di riconciliazione")
    at = page("riconciliazione")
    items = [e for e in at.expander if e.label.startswith("[")]
    for e in items:
        print(f"   {e.label[:110]}")
    proposals = [e for e in items if e.label.startswith("[PROPOSTA]")]
    if len(proposals) != 1 or len(items) != 1:
        fail(f"attesa una sola proposta da confermare, trovati {len(items)} elementi")
    click(at, "✅ Conferma", proposals[0])

    print("4. Motore, testi, approvazioni, invio")
    click(page("giornata"), "Esegui il motore")
    click(page("giornata"), "Genera i testi")
    while (at := page("approvazioni")).expander:
        print(f"   approvo: {at.expander[0].label[:100]}")
        click(at, "✅ Approva", at.expander[0])
    click(page("giornata"), "Ricontrolla e invia")

    with Session(engine) as s:
        sent = s.execute(
            select(Message.id, DunningAction.kind, DunningAction.level, Message.customer_id)
            .join(DunningAction, DunningAction.message_id == Message.id)
            .where(Message.status == MessageStatus.SENT, DunningAction.planned_on == day)
            .order_by(Message.id)
        ).all()  # fmt: skip
    reminder = next((r for r in sent if r.kind == ActionKind.MESSAGE), None)
    notice = next((r for r in sent if r.kind == ActionKind.REMINDER), None)
    if reminder is None or notice is None:
        fail(f"servono un sollecito e un preavviso inviati oggi, inviati: {sent}")

    print("5-6. Risposte dei clienti (Simulatore)")
    reply(reminder.id, "Promessa")
    reply(notice.id, "Contestazione")
    print("   Ricevi e classifica (2 chiamate a Claude)")
    click(page("giornata"), "Ricevi e classifica")
    while (at := page("approvazioni")).expander:  # conferma della promessa, se da approvare
        click(at, "✅ Approva", at.expander[0])
    at = page("giornata")
    if not next(b for b in at.button if b.label.startswith("Genera i testi")).disabled:
        click(at, "Genera i testi")
    at = page("giornata")
    if not next(b for b in at.button if b.label.startswith("Ricontrolla e invia")).disabled:
        click(at, "Ricontrolla e invia")

    print("7. Stima")
    at = page("stima")
    report(at)
    for m in at.metric:
        print(f"   {m.label}: {m.value}")

    print("\nControlli")
    with Session(engine) as s:
        promise = s.scalar(select(Promise).where(Promise.customer_id == reminder.customer_id))
        if promise is None or promise.promised_date != promise_day(day):
            got = promise.promised_date if promise else None
            fail(f"promessa non registrata al {promise_day(day)}: {got}")
        print(f"   promessa: {name(s, reminder.customer_id)} pagherà il "
              f"{promise.promised_date:%d/%m/%Y}, sollecito sospeso")  # fmt: skip
        hold = s.scalar(
            select(Hold).where(Hold.customer_id == notice.customer_id, Hold.released_at.is_(None))
        )
        if hold is None:
            fail("contestazione: nessun blocco")
        what = "sulla fattura" if hold.invoice_id else "su tutto il cliente"
        print(f"   contestazione: {name(s, notice.customer_id)}, blocco {what} ({hold.reason})")
        queued = s.execute(
            select(BankTransaction.description)
            .join(ReconciliationResult,
                  ReconciliationResult.bank_transaction_id == BankTransaction.id)
            .where(ReconciliationResult.outcome == "queued")
        ).scalars().all()  # fmt: skip
        if queued:
            fail(f"movimenti ancora in coda dopo la conferma: {queued}")
        print("   coda di riconciliazione vuota")
    with urllib.request.urlopen(MAILPIT, timeout=5) as resp:  # noqa: S310 (solo Mailpit locale)
        subjects = [m["Subject"] for m in json.load(resp)["messages"]]
    forwarded = [x for x in subjects if x.startswith("[Contestazione]")]
    if not forwarded:
        fail("la contestazione non è stata inoltrata (nessun messaggio in Mailpit)")
    print(f"   inoltro in Mailpit: {forwarded[0]}")
    print("\nIl copione regge: la demo si può fare.")


def name(session: Session, customer_id: int) -> str:
    return session.get(Customer, customer_id).legal_name


if __name__ == "__main__":
    main()
