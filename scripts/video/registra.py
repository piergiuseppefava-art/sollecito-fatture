"""Registra la demo del 7 settembre nell'interfaccia web, con Playwright (Chrome installato,
finestra invisibile 1200×800).

Un solo video lungo; i tratti da tenere (scena, inizio, fine) vanno in segmenti.json. Le attese
e le azioni fuori scena (accesso, approvazioni in blocco, risposte simulate, classificazione)
restano fuori dai segmenti.
Uso (demo coperta appena preparata, server sulla demo e Mailpit accesi; Playwright non è una
dipendenza del progetto: lo porta `--with` solo per questo comando):
    uv run --with playwright python -m scripts.video.registra CARTELLA_USCITA
PARTE=1 registra le scene 1-4, PARTE=2 le scene 5-6 (risposte già classificate);
SALTA_RISPOSTE=1 non chiama Claude (prove). Senza PARTE: tutto, con 2 chiamate a Claude.
"""

import base64
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

os.environ.setdefault("SOLLECITO_DB", "demo")
os.environ.setdefault("SOLLECITO_OGGI", "2026-09-07")

from playwright.sync_api import TimeoutError as PlaywrightTimeout  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.models import DunningAction, Message  # noqa: E402
from app.models.enums import (  # noqa: E402
    ActionKind,
    ActionStatus,
    MessageDirection,
    MessageStatus,
)
from scripts.demo.giornata_7_settembre import ADDRESS, DEMO_USER, demo_password  # noqa: E402
from scripts.demo.posta_12_marzo import ROOT, demo_url  # noqa: E402

URL = os.environ.get("SOLLECITO_URL", ADDRESS)
W, H = 1200, 800

CURSOR = (Path(__file__).with_name("cursore.js")).read_text(encoding="utf-8")


class Recorder:
    def __init__(self, page):
        self.page = page
        self.t0 = 0.0  # tempi assoluti, come i fotogrammi di Chrome
        self.segments: list[dict] = []
        self.open: dict | None = None
        self.pos = (W * 0.7, H * 0.5)

    def now(self) -> float:
        return round(time.time() - self.t0, 3)

    def start(self, scene: int) -> None:
        self.open = {"scena": scene, "inizio": self.now()}

    def stop(self) -> None:
        if self.open:
            self.open["fine"] = self.now()
            self.segments.append(self.open)
            self.open = None

    # --- movimenti ---------------------------------------------------------------------

    def pause(self, seconds: float) -> None:
        self.page.wait_for_timeout(int(seconds * 1000))

    def move(self, x: float, y: float, steps: int = 30) -> None:
        self.page.mouse.move(x, y, steps=steps)
        self.pos = (x, y)

    def glide(self, locator, top: float = 170, speed: float = 22) -> None:
        """Scorre la pagina piano finché l'elemento arriva a `top` pixel dall'alto."""
        locator.wait_for(state="visible", timeout=60_000)
        self.move(W * 0.62, H * 0.55, steps=8)
        for _ in range(400):
            box = locator.bounding_box()
            if box is None:
                break
            dy = box["y"] - top
            if abs(dy) < speed:
                break
            before = box["y"]
            self.page.mouse.wheel(0, max(-speed, min(speed, dy)))
            self.page.wait_for_timeout(16)
            after = locator.bounding_box()
            if after and abs(after["y"] - before) < 1:  # fine pagina
                break

    def to_top(self) -> None:
        self.page.evaluate("window.scrollTo(0, 0)")
        self.pause(0.3)

    def click(self, locator, hold: float = 0.35) -> None:
        locator.wait_for(state="visible", timeout=60_000)
        locator.scroll_into_view_if_needed()
        box = locator.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        self.move(x, y)
        self.pause(hold)
        self.page.mouse.down()
        self.page.wait_for_timeout(90)
        self.page.mouse.up()

    def menu(self, name: str) -> None:
        self.click(self.page.locator("aside.sb").get_by_role("link", name=name), hold=0.2)
        self.idle()

    def idle(self, extra: float = 0.6) -> None:
        """Aspetta che htmx abbia finito (richieste e scambio della pagina)."""
        self.page.wait_for_timeout(300)
        self.page.wait_for_load_state("domcontentloaded", timeout=120_000)
        self.page.wait_for_function("() => !document.querySelector('.htmx-request')",
                                    timeout=120_000)  # fmt: skip
        try:  # qualche pagina tiene aperta una richiesta (anteprime): non si aspetta oltre
            self.page.wait_for_load_state("networkidle", timeout=4_000)
        except PlaywrightTimeout:
            pass
        self.page.wait_for_timeout(int(extra * 1000))


def pending_reminder(day: date) -> int:
    """Il sollecito (email) da approvare oggi: quello che si apre nella scena 4."""
    with Session(create_engine(demo_url())) as s:
        return s.scalar(
            select(DunningAction.id).where(
                DunningAction.planned_on == day,
                DunningAction.kind == ActionKind.MESSAGE,
                DunningAction.status == ActionStatus.PENDING_APPROVAL,
            ).order_by(DunningAction.id)
        )  # fmt: skip


def sent_today(day: date) -> tuple[Message, Message]:
    """Il sollecito e il preavviso inviati oggi (a cui i clienti rispondono)."""
    with Session(create_engine(demo_url())) as s:
        rows = s.execute(
            select(Message.id, Message.customer_id, DunningAction.kind)
            .join(DunningAction, DunningAction.message_id == Message.id)
            .where(Message.status == MessageStatus.SENT, DunningAction.planned_on == day)
            .order_by(Message.id)
        ).all()
    reminder = next(r for r in rows if r.kind == ActionKind.MESSAGE)
    notice = next(r for r in rows if r.kind == ActionKind.REMINDER)
    return reminder, notice


def to_review() -> int:
    with Session(create_engine(demo_url())) as s:
        return s.scalar(select(func.count(Message.id)).where(
            Message.direction == MessageDirection.INBOUND,
            Message.status == MessageStatus.TO_REVIEW))  # fmt: skip


def replies_off_screen() -> None:
    """Le due risposte dal simulatore e «Ricevi le risposte» (2 chiamate a Claude), con lo
    stesso percorso della prova a vuoto."""
    from scripts.demo.prova_7_settembre import Browser, reply  # noqa: PLC0415

    reminder, notice = sent_today(date.fromisoformat(os.environ["SOLLECITO_OGGI"]))
    b = Browser()
    reply(b, reminder.id, "Promessa")
    reply(b, notice.id, "Contestazione")
    print("   Ricevi le risposte (2 chiamate a Claude)")
    b.click("/azioni/ricevi-risposte")


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    day = date.fromisoformat(os.environ["SOLLECITO_OGGI"])
    files = sorted((ROOT / "data" / "demo" / "estratti").glob(f"*_{day}.csv"))
    assert len(files) == 2, files
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(viewport={"width": W, "height": H}, device_scale_factor=2,
                                  locale="it-IT", bypass_csp=True)  # fmt: skip
        ctx.add_init_script(CURSOR)
        page = ctx.new_page()
        # Accesso, fuori registrazione.
        page.goto(URL + "/accedi")
        page.fill("#email", DEMO_USER[0])
        page.fill("#password", demo_password())
        page.click("button[type=submit]")
        page.wait_for_load_state("networkidle")

        frames_dir = out / "fotogrammi"
        frames_dir.mkdir(exist_ok=True)
        frames: list[tuple[float, str]] = []
        cdp = ctx.new_cdp_session(page)

        def on_frame(ev):
            path = frames_dir / f"{len(frames):06d}.jpg"
            path.write_bytes(base64.b64decode(ev["data"]))
            frames.append((ev["metadata"]["timestamp"], str(path)))
            cdp.send("Page.screencastFrameAck", {"sessionId": ev["sessionId"]})

        cdp.on("Page.screencastFrame", on_frame)
        cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92,
                                          "maxWidth": W * 2, "maxHeight": H * 2})  # fmt: skip
        r = Recorder(page)
        r.idle(1.0)

        parte = os.environ.get("PARTE", "tutto")  # 1: scene 1-4 · 2: scene 5-6
        skip = os.environ.get("SALTA_RISPOSTE") == "1"  # prove senza chiamate a Claude
        if parte != "2":
            # 1. Dashboard al mattino: gli indicatori, poi «Da fare oggi»
            r.start(1)
            r.move(W * 0.55, H * 0.35, steps=20)
            r.pause(2.6)
            r.glide(page.locator(".todo-card"), top=90, speed=8)
            r.pause(2.4)
            r.stop()

            # 2. Estratto conto: dalla cosa da fare al caricamento dei due file
            r.start(2)
            r.click(page.get_by_role("link", name="Carica l'estratto conto di oggi"))
            r.stop()
            r.idle()
            r.start(2)
            r.pause(1.0)
            upload = page.locator("form[hx-post='/incassi/estratti']").last
            r.glide(upload, top=260, speed=10)
            upload.locator("input[type=file]").set_input_files([str(f) for f in files])
            r.pause(1.4)
            r.click(upload.get_by_role("button", name="Importa e riconcilia"))
            r.stop()
            r.idle()
            r.to_top()
            r.start(2)
            r.pause(3.2)  # il messaggio «2 estratti importati, 15 incassi abbinati»
            r.stop()

            # 3. Da verificare: la proposta incerta, il perché, la conferma
            r.start(3)
            r.click(page.get_by_role("link", name="Da verificare"))
            r.stop()
            r.idle()
            r.start(3)
            r.pause(1.0)
            r.glide(page.get_by_text("Perché chiede a te").first, top=330, speed=8)
            r.pause(2.4)
            r.click(page.get_by_role("button", name="Conferma l'abbinamento").first)
            r.stop()
            r.idle()
            r.to_top()
            r.start(3)
            r.pause(2.2)
            r.stop()

            # 4. Solleciti: prepara, apri il sollecito, approva; poi invia
            r.menu("Solleciti")
            r.start(4)
            r.pause(0.8)
            r.click(page.get_by_role("button", name="Prepara i solleciti di oggi"))
            r.pause(1.2)
            r.click(page.locator("#confirm-ok"))
            r.stop()
            r.idle()
            r.start(4)
            r.pause(2.0)
            r.click(page.locator(f"a.row-link[href='/solleciti/{pending_reminder(day)}']"))
            r.stop()
            r.idle()
            r.start(4)
            r.pause(0.8)
            r.glide(page.get_by_role("heading", name="Anteprima"), top=90, speed=7)
            r.pause(2.4)
            r.glide(page.get_by_role("heading", name="Dati calcolati dal codice"), top=120,
                    speed=7)  # fmt: skip
            r.pause(1.6)
            r.click(page.get_by_role("button", name="Approva", exact=True))
            r.stop()
            r.idle()
            # Fuori scena: la telefonata approvata in blocco.
            page.goto(URL + "/solleciti?scheda=approvare")
            r.idle()
            boxes = page.locator("input[name=id]")
            for i in range(boxes.count()):
                boxes.nth(i).check()
            if boxes.count():
                page.get_by_role("button", name="Approva i selezionati").click()
                page.wait_for_timeout(500)
                if page.locator("#confirm[open]").count():
                    page.locator("#confirm-ok").click()
                r.idle()
            page.goto(URL + "/solleciti?scheda=pronti")
            r.idle()
            r.start(4)
            r.pause(1.0)
            r.click(page.get_by_role("button", name="Invia ora"))
            r.pause(1.0)
            r.click(page.locator("#confirm-ok"))
            r.stop()
            r.idle()
            r.start(4)
            r.pause(2.6)
            r.stop()

            if not skip:
                replies_off_screen()

        if parte != "1":
            skip = skip if parte == "tutto" else False
            # 5. Risposte: quella da guardare (la contestazione), poi la promessa sul cliente
            if not skip and to_review():
                page.goto(URL + "/solleciti?scheda=risposte")
                r.idle()
                r.start(5)
                r.pause(1.4)
                r.glide(page.locator(".reply-card").first, top=90, speed=8)
                r.pause(3.4)
                r.stop()
            if not skip:
                reminder, _ = sent_today(day)
                page.goto(f"{URL}/clienti/{reminder.customer_id}")
                r.idle()
                r.start(5)
                r.pause(1.2)
                r.click(page.get_by_role("link", name="Promesse e blocchi"))
                r.idle(0.2)
                r.glide(page.get_by_role("link", name="Promesse e blocchi"), top=110, speed=10)
                r.pause(3.0)
                r.stop()

            # 6. Stima
            r.menu("Report e statistiche")
            r.start(6)
            r.click(page.get_by_role("link", name="Stima"))
            r.idle(0.3)
            r.glide(page.get_by_text("Scenario prudente").first, top=110, speed=9)
            r.pause(3.6)
            r.stop()

        cdp.send("Page.stopScreencast")
        ctx.close()
        browser.close()
    (out / "segmenti.json").write_text(json.dumps({"fotogrammi": frames, "segmenti": r.segments},
                                                  indent=2), encoding="utf-8")  # fmt: skip
    print("fotogrammi:", len(frames))
    for s in r.segments:
        print(f"   scena {s['scena']}: {s['inizio']}–{s['fine']} ({s['fine'] - s['inizio']:.1f} s)")


if __name__ == "__main__":
    main()
