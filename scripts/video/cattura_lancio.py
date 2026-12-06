"""Fotografa le pagine vere della demo del 7 settembre per il video di lancio (HyperFrames).

Segue lo stesso percorso di `registra.py` (estratto conto, verifica, solleciti, risposte), ma
invece di registrare salva, per ogni momento, la pagina intera e ogni scheda (`.card`) come
PNG ad alta definizione (finestra 1440×900, densità 2), più l'HTML del contenuto.
Uso (demo appena preparata, server sulla demo e Mailpit accesi):
    uv run --with playwright python -m scripts.video.cattura_lancio CARTELLA_USCITA
SALTA_RISPOSTE=1 non chiama Claude; senza: 2 chiamate (meno di 1 centesimo).
"""

import os
import re
import sys
from datetime import date
from pathlib import Path

os.environ.setdefault("SOLLECITO_DB", "demo")
os.environ.setdefault("SOLLECITO_OGGI", "2026-09-07")

from playwright.sync_api import TimeoutError as PlaywrightTimeout  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from scripts.demo.giornata_7_settembre import ADDRESS, DEMO_USER, demo_password  # noqa: E402
from scripts.demo.posta_12_marzo import ROOT  # noqa: E402
from scripts.video.registra import pending_reminder, replies_off_screen, sent_today  # noqa: E402

URL = os.environ.get("SOLLECITO_URL", ADDRESS)
W, H = 1440, 900


def slug(text: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return text[:40] or "senza-titolo"


class Camera:
    def __init__(self, page, out: Path):
        self.page = page
        self.out = out
        self.n = 0

    def idle(self, extra: float = 0.5) -> None:
        self.page.wait_for_timeout(300)
        self.page.wait_for_load_state("domcontentloaded", timeout=120_000)
        self.page.wait_for_function("() => !document.querySelector('.htmx-request')",
                                    timeout=120_000)  # fmt: skip
        try:
            self.page.wait_for_load_state("networkidle", timeout=4_000)
        except PlaywrightTimeout:
            pass
        self.page.wait_for_timeout(int(extra * 1000))

    def snap(self, name: str) -> None:
        """Pagina (finestra e intera), ogni scheda visibile e l'HTML del contenuto."""
        self.n += 1
        base = f"{self.n:02d}_{name}"
        self.page.evaluate("window.scrollTo(0, 0)")
        self.page.wait_for_timeout(250)
        self.page.screenshot(path=str(self.out / f"{base}.png"))
        self.page.screenshot(path=str(self.out / f"{base}_intera.png"), full_page=True)
        cards = self.page.locator("main .card")
        for i in range(cards.count()):
            card = cards.nth(i)
            if not card.is_visible():
                continue
            head = card.locator(".card-head, h2, h3").first
            title = head.inner_text() if head.count() else ""
            try:
                card.screenshot(path=str(self.out / f"{base}__{i:02d}_{slug(title)}.png"))
            except PlaywrightTimeout:
                pass
        html = self.page.locator("main").first.inner_html()
        (self.out / f"{base}.html").write_text(html, encoding="utf-8")
        print("  ", base)


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    day = date.fromisoformat(os.environ["SOLLECITO_OGGI"])
    files = sorted((ROOT / "data" / "demo" / "estratti").glob(f"*_{day}.csv"))
    assert len(files) == 2, files
    skip = os.environ.get("SALTA_RISPOSTE") == "1"
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(viewport={"width": W, "height": H}, device_scale_factor=2,
                                  locale="it-IT")  # fmt: skip
        page = ctx.new_page()
        c = Camera(page, out)
        page.goto(URL + "/accedi")
        page.fill("#email", DEMO_USER[0])
        page.fill("#password", demo_password())
        page.click("button[type=submit]")
        c.idle(1.0)

        # Mattino: dashboard, fatture, scadenzario
        c.snap("dashboard_mattino")
        for path, name in [("/fatture", "fatture"), ("/scadenzario", "scadenzario"),
                           ("/clienti", "clienti")]:  # fmt: skip
            page.goto(URL + path)
            c.idle()
            c.snap(name)

        # Estratto conto
        page.goto(URL + "/incassi?scheda=estratti")
        c.idle()
        c.snap("estratti_prima")
        upload = page.locator("form[hx-post='/incassi/estratti']").last
        upload.locator("input[type=file]").set_input_files([str(f) for f in files])
        page.wait_for_timeout(600)
        c.snap("estratti_file_scelti")
        upload.get_by_role("button", name="Importa e riconcilia").click()
        c.idle(1.0)
        c.snap("estratti_importati")
        page.goto(URL + "/incassi")
        c.idle()
        c.snap("incassi_dopo")

        # Da verificare: la proposta incerta, poi la conferma
        page.get_by_role("link", name="Da verificare").first.click()
        c.idle()
        c.snap("da_verificare")
        page.get_by_role("button", name="Conferma l'abbinamento").first.click()
        c.idle(1.0)
        c.snap("verificato")

        # Solleciti: prepara, dettaglio, approva, invia
        page.goto(URL + "/solleciti")
        c.idle()
        c.snap("solleciti_prima")
        page.get_by_role("button", name="Prepara i solleciti di oggi").click()
        page.wait_for_timeout(800)
        page.locator("#confirm-ok").click()
        c.idle(1.0)
        c.snap("solleciti_preparati")
        action = pending_reminder(day)
        page.goto(f"{URL}/solleciti/{action}")
        c.idle(1.5)
        c.snap("sollecito_dettaglio")
        page.get_by_role("button", name="Approva", exact=True).click()
        c.idle(1.0)
        c.snap("sollecito_approvato")
        page.goto(URL + "/solleciti?scheda=approvare")
        c.idle()
        boxes = page.locator("input[name=id]")
        for i in range(boxes.count()):
            boxes.nth(i).check()
        if boxes.count():
            page.get_by_role("button", name="Approva i selezionati").click()
            page.wait_for_timeout(500)
            if page.locator("#confirm[open]").count():
                page.locator("#confirm-ok").click()
            c.idle()
        page.goto(URL + "/solleciti?scheda=pronti")
        c.idle()
        c.snap("pronti_da_inviare")
        page.get_by_role("button", name="Invia ora").click()
        page.wait_for_timeout(800)
        page.locator("#confirm-ok").click()
        c.idle(1.0)
        c.snap("inviati")

        # Risposte dei clienti (2 chiamate a Claude), cliente con la promessa
        if not skip:
            replies_off_screen()
            page.goto(URL + "/solleciti?scheda=risposte")
            c.idle(1.0)
            c.snap("risposte")
            reminder, notice = sent_today(day)
            page.goto(f"{URL}/clienti/{reminder.customer_id}")
            c.idle()
            c.snap("cliente_promessa")
            page.get_by_role("link", name="Promesse e blocchi").click()
            c.idle()
            c.snap("cliente_promessa_blocchi")
            page.goto(f"{URL}/clienti/{notice.customer_id}")
            c.idle()
            page.get_by_role("link", name="Promesse e blocchi").click()
            c.idle()
            c.snap("cliente_contestazione_blocchi")

        # Fine giornata
        page.goto(URL + "/")
        c.idle(1.0)
        c.snap("dashboard_sera")
        page.goto(URL + "/report?scheda=stima")
        c.idle(1.0)
        c.snap("stima")
        ctx.close()
        browser.close()


if __name__ == "__main__":
    main()
