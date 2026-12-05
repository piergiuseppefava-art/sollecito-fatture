"""Prova a vuoto della demo della Fase 12: il copione di docs/DEMO.md, passo per passo.

    mailpit                                   # in un altro terminale
    uv run python -m scripts.demo.giornata_7_settembre      # prepara la demo al 6 settembre 2026
    uv run python -m scripts.demo.prova_7_settembre  # 2 chiamate a Claude (classificazione)

Usa l'interfaccia web come l'utente della demo (il client di FastAPI, senza browser): accede,
fa i clic del copione e controlla che succeda quello che il copione dice: report; estratto del
giorno abbinato quasi tutto da solo; la sola proposta incerta confermata con un clic; solleciti
preparati, approvati e inviati; due risposte simulate (una promessa che sospende il sollecito
fino alla data detta dal cliente, una contestazione che blocca la fattura e arriva al
commerciale in Mailpit); stima. Legge il database solo per scegliere a quali messaggi
rispondere e per i controlli finali. Si ferma al primo errore. Lavora sul database della demo:
dopo la prova, per fare la demo, si rilancia `giornata_7_settembre`.
"""

import html
import json
import os
import re
import sys
import urllib.request
from datetime import date

os.environ["SOLLECITO_DB"] = "demo"
os.environ.setdefault("SOLLECITO_OGGI", "2026-09-07")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.api.main import app  # noqa: E402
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
from scripts.demo.giornata_7_settembre import ACCESS, DEMO_USER, demo_password  # noqa: E402
from scripts.demo.posta_12_marzo import ROOT, demo_url  # noqa: E402
from web.views.simulator import promise_day  # noqa: E402

MAILPIT = "http://127.0.0.1:8025/api/v1/messages?limit=200"


def fail(text: str) -> None:
    sys.exit(f"NON VA: {text}")


class Browser:
    """Un utente nell'interfaccia: accesso, pagine, clic (POST con il token CSRF, come htmx)."""

    def __init__(self) -> None:
        if not ACCESS.exists():
            fail(f"manca {ACCESS.relative_to(ROOT)}: prima scripts.demo.giornata_7_settembre")
        self.client = TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False)
        r = self.client.post("/accedi", data={"email": DEMO_USER[0], "password": demo_password()})
        if r.status_code != 303:
            fail(f"accesso non riuscito per {DEMO_USER[0]} ({r.status_code})")
        found = re.search(r'"X-CSRF-Token": "([^"]+)"', self.get("/"))
        if not found:
            fail("token CSRF non trovato nella pagina")
        self.headers = {"X-CSRF-Token": found.group(1), "HX-Request": "true",
                        "Origin": "http://127.0.0.1:8000"}  # fmt: skip

    def get(self, url: str) -> str:
        r = self.client.get(url)
        if r.status_code != 200:
            fail(f"{url}: risposta {r.status_code}")
        return r.text

    def click(self, url: str, data=None, files=None, optional: bool = False) -> str:
        """Il messaggio che compare in basso dopo il clic; un errore ferma la prova."""
        r = self.client.post(url, data=data, files=files, headers=self.headers)
        if r.status_code >= 400:
            fail(f"{url}: risposta {r.status_code}")
        toast = json.loads(r.headers.get("HX-Trigger", "{}")).get("toast", {})
        text = toast.get("text", "")
        if toast.get("kind") == "err" and not optional:
            fail(f"{url}: {text}")
        print(f"   → {text}")
        return text


def kpis(page: str) -> list[tuple[str, str]]:
    labels = re.findall(r'class="kpi-label">([^<]+)<', page)
    values = [re.sub(r"<[^>]+>", " ", v) for v in
              re.findall(r'class="kpi-value[^"]*">(.*?)</div>', page, re.S)]  # fmt: skip
    return [(html.unescape(a).strip(), " ".join(html.unescape(b).split()))
            for a, b in zip(labels, values, strict=False)]  # fmt: skip


def approve_all(b: Browser) -> int:
    ids = re.findall(r'name="id" value="(\d+)"', b.get("/solleciti?scheda=approvare"))
    if ids:
        b.click("/solleciti/approva", data={"id": ids})
    return len(ids)


def send_ready(b: Browser, optional: bool = False) -> None:
    page = b.get("/solleciti?scheda=pronti")
    if 'hx-post="/solleciti/invia"' not in page:
        if optional:
            return
        fail("nessun sollecito pronto da inviare")
    b.click("/solleciti/invia")


def reply(b: Browser, msg_id: int, example: str) -> None:
    panel = b.get(f"/demo/simulatore?messaggio={msg_id}&esempio={example}")
    found = re.search(r'<textarea[^>]*name="testo"[^>]*>(.*?)</textarea>', panel, re.S)
    if not found:
        fail("simulatore: testo d'esempio non trovato")
    text = html.unescape(found.group(1)).strip()
    print(f"   {example}: «{text.splitlines()[0]}»")
    b.click("/demo/simulatore", data={"messaggio": str(msg_id), "testo": text})


def main() -> None:
    day = date.fromisoformat(os.environ["SOLLECITO_OGGI"])
    engine = create_engine(demo_url())
    b = Browser()

    print("1. Report")
    for label, value in kpis(b.get("/report"))[:5]:
        print(f"   {label}: {value}")

    print(f"2. Estratto conto del {day:%d/%m/%Y} (Incassi › Carica estratto conto)")
    files = sorted((ROOT / "data" / "demo" / "estratti").glob(f"*_{day}.csv"))
    if not files:
        fail("nessun estratto del giorno: lanciare prima scripts.demo.giornata_7_settembre")
    b.click("/incassi/estratti",
            files=[("file", (f.name, f.read_bytes(), "text/csv")) for f in files])  # fmt: skip

    print("3. Incassi da verificare")
    page = b.get("/incassi")
    proposals = re.findall(r'hx-post="/incassi/(\d+)/conferma"', page)
    manual = set(re.findall(r'hx-post="/incassi/(\d+)/abbina"', page))
    print(f"   {len(proposals)} proposte, {len(manual)} da abbinare a mano")
    if len(proposals) != 1 or manual:
        fail("attesa una sola proposta da confermare e nessun movimento da abbinare a mano")
    b.click(f"/incassi/{proposals[0]}/conferma")

    print("4. Solleciti: prepara, approva, invia")
    b.click("/solleciti/prepara")
    print(f"   da approvare: {approve_all(b)}")
    send_ready(b)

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

    print("5-6. Risposte dei clienti (Dashboard › Simula una risposta)")
    reply(b, reminder.id, "Promessa")
    reply(b, notice.id, "Contestazione")
    print("   Ricevi le risposte (2 chiamate a Claude)")
    b.click("/azioni/ricevi-risposte")
    if approve_all(b):  # conferma della promessa, se da approvare
        send_ready(b, optional=True)
    cards = b.get("/solleciti?scheda=risposte").count('class="card reply-card"')
    print(f"   risposte da guardare: {cards}")

    print("7. Stima")
    for label, value in kpis(b.get("/report?scheda=stima")):
        print(f"   {label}: {value}")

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
        print("   incassi da verificare: nessuno")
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
