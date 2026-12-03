"""Registra la demo coperta del 7 settembre con Playwright (Chrome installato, finestra invisibile).

Un solo video lungo; i tratti da tenere (scena, inizio, fine) vanno in segmenti.json. Le attese
e le azioni fuori scena restano fuori dai segmenti.
Uso (demo coperta appena preparata, dashboard e Mailpit accesi; Playwright non è una dipendenza
del progetto: lo porta `--with` solo per questo comando):
    uv run --with playwright python -m scripts.video.registra CARTELLA_USCITA
PARTE=1 registra le scene 1-4, PARTE=2 le scene 5-6 (risposte già classificate);
SALTA_RISPOSTE=1 non chiama Claude (prove). Senza PARTE: tutto, con 2 chiamate a Claude.
"""

import base64
import json
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

os.environ.setdefault("SOLLECITO_DB", "demo")
os.environ.setdefault("SOLLECITO_OGGI", "2026-09-07")

from playwright.sync_api import sync_playwright  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.models import DunningAction, Message  # noqa: E402
from app.models.enums import ActionKind, MessageDirection, MessageStatus  # noqa: E402
from scripts.demo.posta_12_marzo import ROOT, demo_url  # noqa: E402

URL = "http://localhost:8501/"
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
        self.page.mouse.move(W * 0.62, H * 0.5)
        for _ in range(60):
            self.page.mouse.wheel(0, -400)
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
        link = self.page.locator('[data-testid="stSidebar"]').get_by_role(
            "link", name=re.compile(rf"^{name}")
        )
        self.click(link, hold=0.2)
        self.idle()

    def idle(self, extra: float = 0.6) -> None:
        """Aspetta che Streamlit abbia finito di ridisegnare la pagina."""
        self.page.wait_for_timeout(400)
        self.page.wait_for_function(
            "() => !document.querySelector('[data-testid=\"stStatusWidget\"]')", timeout=120_000
        )
        self.page.wait_for_timeout(int(extra * 1000))


def button(page, name: str, nth: int = 0):
    return page.get_by_role("button", name=name).nth(nth)


def text(page, value: str):
    return page.get_by_text(value, exact=False).first


def sent_today(day: str) -> tuple[int, int]:
    """Il sollecito e il preavviso inviati oggi (a cui i clienti rispondono)."""
    with Session(create_engine(demo_url())) as s:
        rows = s.execute(
            select(Message.id, DunningAction.kind)
            .join(DunningAction, DunningAction.message_id == Message.id)
            .where(Message.status == MessageStatus.SENT, DunningAction.planned_on == day)
            .order_by(Message.id)
        ).all()
    reminder = next(r.id for r in rows if r.kind == ActionKind.MESSAGE)
    notice = next(r.id for r in rows if r.kind == ActionKind.REMINDER)
    return reminder, notice


def to_review() -> int:
    with Session(create_engine(demo_url())) as s:
        return s.scalar(select(func.count(Message.id)).where(
            Message.direction == MessageDirection.INBOUND,
            Message.status == MessageStatus.TO_REVIEW))  # fmt: skip


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    day = os.environ["SOLLECITO_OGGI"]
    files = sorted((ROOT / "data" / "demo" / "estratti").glob(f"*_{day}.csv"))
    assert len(files) == 2, files
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(viewport={"width": W, "height": H}, device_scale_factor=2,
                                  locale="it-IT")  # fmt: skip
        ctx.add_init_script(CURSOR)
        page = ctx.new_page()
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
        page.goto(URL)
        r.idle(1.5)
        name = page.get_by_role("textbox", name="Il tuo nome")
        name.fill("Amministrazione")
        name.press("Enter")
        page.locator(".sl-brand").first.click()
        r.idle(1)
        r.to_top()

        parte = os.environ.get("PARTE", "tutto")  # 1: scene 1-4 · 2: scene 5-6
        if parte != "2":
            # 1. Panoramica
            r.start(1)
            r.move(W * 0.62, H * 0.45, steps=20)
            r.pause(2.2)
            r.glide(text(page, "Scaduto per anzianità"), top=120, speed=9)
            r.pause(2.5)
            r.stop()

            # 2. Giornata: estratti del giorno
            r.to_top()
            r.menu("Giornata")
            r.start(2)
            r.pause(1.2)
            r.glide(text(page, "File della banca (CSV"), top=260, speed=10)
            r.pause(0.6)
            upload = page.locator('[data-testid="stFileUploaderDropzone"]').first
            r.move(*(lambda b: (b["x"] + 80, b["y"] + b["height"] / 2))(upload.bounding_box()))
            r.pause(0.4)
            page.locator('input[type="file"]').first.set_input_files([str(f) for f in files])
            r.pause(1.6)
            r.click(button(page, "Importa e riconcilia"))
            r.stop()
            r.idle(0.3)
            r.to_top()
            r.start(2)
            r.pause(1.0)
            r.glide(text(page, "movimenti di oggi"), top=260, speed=10)
            r.pause(3.0)
            r.stop()

            # 3. Riconciliazione: la proposta da confermare
            r.start(3)
            r.click(page.get_by_role("link", name=re.compile("Verifica i movimenti incerti")))
            r.stop()
            r.idle()
            r.start(3)
            r.pause(1.2)
            r.glide(text(page, "Perché chiede a te"), top=330, speed=8)
            r.pause(2.2)
            r.click(page.get_by_role("button", name=re.compile("Conferma$")).first)
            r.stop()
            r.idle()
            r.to_top()
            r.start(3)
            r.pause(2.2)
            r.stop()

            # 4. Solleciti: prepara, approva, invia
            r.menu("Giornata")
            r.start(4)
            r.glide(page.get_by_text("Prepara i solleciti di oggi").first, top=200, speed=12)
            r.pause(0.8)
            r.click(button(page, "Prepara i solleciti di oggi"))
            r.stop()
            r.idle()
            r.menu("Approvazioni")
            r.start(4)
            r.pause(1.0)
            orione = page.locator(".sl-item-title", has_text="Cliente Orione").first
            r.glide(orione, top=90, speed=12)
            r.pause(1.2)
            r.glide(page.locator(".sl-mail-body").first, top=150, speed=6)
            r.pause(2.0)
            card = page.locator('[class*="st-key-card-action"]', has=orione)
            r.click(card.get_by_role("button", name=re.compile("Approva")))
            r.stop()
            r.idle()
            while page.get_by_role("button", name=re.compile("Approva")).count():  # fuori scena
                page.get_by_role("button", name=re.compile("Approva")).first.click()
                r.idle()
            r.menu("Giornata")
            r.start(4)
            r.glide(page.get_by_text("Invia le email approvate").first, top=180, speed=12)
            r.pause(0.8)
            r.click(button(page, "Ricontrolla e invia"))
            r.stop()
            r.idle()
            r.start(4)
            r.pause(2.0)
            r.stop()

            # Fuori scena: le risposte dei clienti (Simulatore) e la classificazione con Claude.
            skip = os.environ.get("SALTA_RISPOSTE") == "1"  # prove senza chiamate a Claude
            from scripts.demo.prova_7_settembre import reply  # AppTest, stesso database
            from scripts.demo.prova_12_marzo import click
            from scripts.demo.prova_12_marzo import page as app_page

            if not skip:
                reminder, notice = sent_today(date.fromisoformat(day))
                reply(reminder, "Promessa")
                reply(notice, "Contestazione")
                print("   Ricevi e classifica (2 chiamate a Claude)")
                click(app_page("giornata"), "Ricevi e classifica")

        if parte != "1":
            skip = skip if parte == "tutto" else False
            # 5. Risposte e scheda cliente
            if not skip and to_review():  # risposte rimaste da decidere a una persona
                r.menu("Risposte")
                r.start(5)
                r.pause(1.2)
                r.glide(text(page, "Cosa ha capito il sistema"), top=200, speed=8)
                r.pause(3.0)
                r.stop()
            shown_replies = not skip and to_review()
            r.menu("Clienti")
            pick = page.get_by_role("combobox", name="Cliente (scrivi per cercare)")
            for who in ("Orione",) if shown_replies else ("Orione", "Uniform"):
                r.start(5)
                r.click(pick)
                page.keyboard.type(who, delay=90)
                r.pause(0.5)
                page.keyboard.press("Enter")
                r.stop()
                r.idle()
                r.to_top()
                r.start(5)
                r.glide(page.locator(".sl-item-title").first, top=200, speed=10)
                r.pause(1.0)
                r.click(page.get_by_role("tab", name="Blocchi e promesse"))
                r.pause(0.8)
                r.glide(page.get_by_role("tab", name="Blocchi e promesse"), top=120, speed=10)
                r.pause(2.8)
                r.stop()
                r.to_top()

            # 6. Stima
            r.menu("Stima")
            r.start(6)
            r.pause(1.0)
            r.glide(text(page, "In un anno."), top=90, speed=10)
            r.pause(3.5)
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
