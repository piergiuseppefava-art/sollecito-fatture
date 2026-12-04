"""Verifica della Fase 10: una giornata completa fatta SOLO dalla dashboard.

    mailpit                                   # in un altro terminale
    uv run python -m scripts.demo.giornata_12_marzo      # prepara la demo al giorno prima
    uv run python -m scripts.demo.prova_12_marzo  # ~5 chiamate a Claude (classificazione)

Apre le pagine della dashboard come un utente (`streamlit.testing`, senza browser) e clicca
gli stessi pulsanti: estratto del giorno, motore, testi, approvazioni (una modifica, un
rinvio), invio, risposte dal Simulatore, ricezione e classificazione, avvisi, coda delle
risposte, coda di riconciliazione (conferma delle proposte, rottami esclusi), andamento.
Nessun accesso diretto al database: tutto passa dalle pagine. Si ferma al primo errore.
"""

import html
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.environ["SOLLECITO_DB"] = "demo"
os.environ.setdefault("SOLLECITO_OGGI", "2026-03-12")

from streamlit.testing.v1 import AppTest  # noqa: E402

USER = "verifica"


def page(name: str) -> AppTest:
    at = AppTest.from_string(f"""
import streamlit as st
from dashboard import common
from dashboard.views import {name}
c = common.sidebar(); st.session_state["_ctx"] = c
common.flash()
try:
    {name}.render()
finally:
    c.session.close()
""", default_timeout=300)  # fmt: skip
    at.run()
    at.sidebar.text_input(key="user").set_value(USER).run()
    return at


def report(at: AppTest) -> None:
    if at.exception:
        sys.exit(f"ECCEZIONE: {[e.value for e in at.exception]}")
    for s in at.success:
        print(f"   ok: {s.value}")
    errors = [e.value for e in at.error]
    if errors:
        sys.exit(f"ERRORE: {errors}")


def kpis(at: AppTest) -> list[tuple[str, str]]:
    """I riquadri dei numeri (dashboard/ui.py, in HTML): etichetta e valore, o le metriche."""
    found = []
    for el in at.get("html"):
        for label, value in re.findall(
            r'class="sl-label"><span>(.*?)</span>.*?class="sl-value">(.*?)</div>', el.proto.body
        ):
            found.append((html.unescape(label), html.unescape(re.sub(r"<[^>]+>", " ", value))))
    return found or [(m.label, m.value) for m in at.metric]


def click(at: AppTest, prefix: str, scope=None) -> AppTest:
    next(b for b in (scope or at).button if b.label.startswith(prefix)).click().run()
    report(at)
    return at


def expander(at: AppTest, start: str):
    return next(e for e in at.expander if e.label.startswith(start))


def keyed(at: AppTest, prefix: str) -> list:
    """Bottoni delle schede (Approvazioni, Riconciliazione): chiave «ok12», «conf7»…"""
    return [b for b in at.button if (b.key or "").startswith(prefix)
            and (b.key or "")[len(prefix):].isdigit()]  # fmt: skip


def press(at: AppTest, button) -> AppTest:
    button.click().run()
    report(at)
    return at


def approve_all() -> None:
    while ok := keyed(at := page("approvazioni"), "ok"):
        print(f"   approvo l'azione {ok[0].key[2:]}")
        press(at, ok[0])


def do(key: str, optional: bool = False) -> AppTest | None:
    """Il pulsante di una riga della pagina Oggi: «prepare», «send», «receive», «texts»."""
    at = page("oggi")
    b = next((b for b in at.button if b.key == f"do-{key}"), None)
    if b is None or b.disabled:
        if optional:
            return None
        sys.exit(f"Nella pagina Oggi manca il pulsante «{key}» (o è spento)")
    return press(at, b)


def missing_texts() -> None:
    """«Scrivi i testi mancanti» c'è solo se qualche azione è ancora senza testo."""
    do("texts", optional=True)


def main() -> None:
    day = os.environ["SOLLECITO_OGGI"]
    print(f"1. Estratto conto del {day}")
    at = page("oggi")
    files = sorted((ROOT / "data" / "demo" / "estratti").glob(f"*_{day}.csv"))
    if not files:
        sys.exit("Nessun estratto del giorno: lanciare prima scripts.demo.giornata_12_marzo")
    for f in files:
        at.file_uploader[0].upload(f.name, f.read_bytes(), "text/csv")
    click(at, "Importa e riconcilia")
    print("2-3. Motore e testi")
    do("prepare")
    missing_texts()
    print("4. Approvazioni")
    at = page("approvazioni")
    if not keyed(at, "ok"):
        sys.exit("Nessuna azione da approvare")
    area = next(t for t in at.text_area if (t.key or "").startswith("body"))  # un sollecito
    extra = "Gentili signori,\n\nVi contatteremo anche per telefono."
    area.set_value(area.value.replace("Gentili signori,", extra, 1))
    press(at, at.button(key=f"save{area.key[4:]}"))
    at = page("approvazioni")
    every = [t for t in at.toggle if t.key == "all-approvazioni"]  # una scheda alla volta
    if every:
        every[0].set_value(True).run()
        press(at, keyed(at, "laterbtn")[-1])  # rimanda l'ultima: le altre si approvano
    approve_all()
    print("5. Invio")
    do("send")
    print("6. Risposte dei clienti (Simulatore)")
    for index, example in enumerate(["Già pagato", "Contestazione", "Copia fattura", "Promessa"]):
        at = page("simulatore")
        next(s for s in at.selectbox if s.label == "Esempio").set_value(example).run()
        messages = next(s for s in at.selectbox if s.label == "Rispondi al messaggio")
        messages.select_index(index % len(messages.options)).run()
        click(at, "Invia la risposta")
    print("7. Ricevi e classifica")
    do("receive")
    print("8. Avvisi nati dalle risposte (documenti, conferma della promessa)")
    approve_all()
    missing_texts()
    do("send", optional=True)
    print("9. Coda delle risposte")
    while done := keyed(at := page("risposte"), "done"):
        at.text_input(key=f"note{done[0].key[4:]}").set_value("gestita dalla verifica")
        press(at, done[0])
    print("10. Coda di riconciliazione")
    while True:
        at = page("riconciliazione")
        items = keyed(at, "ignbtn")
        if not items:
            break
        tx = items[0].key[6:]
        conf = keyed(at, f"conf{tx}")
        if conf:
            press(at, conf[0])
        else:
            at.text_input(key=f"why{tx}").set_value("non paga fatture")
            press(at, items[0])
    print("11. Andamento")
    at = page("andamento")
    report(at)
    for label, value in kpis(at):
        print(f"   {label}: {value}")
    print("\nGiornata completa fatta solo dalla dashboard.")


if __name__ == "__main__":
    main()
