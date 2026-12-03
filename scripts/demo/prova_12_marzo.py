"""Verifica della Fase 10: una giornata completa fatta SOLO dalla dashboard.

    mailpit                                   # in un altro terminale
    uv run python -m scripts.demo.giornata_12_marzo      # prepara la demo al giorno prima
    uv run python -m scripts.demo.prova_12_marzo  # ~5 chiamate a Claude (classificazione)

Apre le pagine della dashboard come un utente (`streamlit.testing`, senza browser) e clicca
gli stessi pulsanti: estratto del giorno, motore, testi, approvazioni (una modifica, un
rinvio), invio, risposte dal Simulatore, ricezione e classificazione, avvisi, coda delle
risposte, coda di riconciliazione (conferma delle proposte, rottami esclusi), panoramica.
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


def main() -> None:
    day = os.environ["SOLLECITO_OGGI"]
    print(f"1. Estratto conto del {day}")
    at = page("giornata")
    files = sorted((ROOT / "data" / "demo" / "estratti").glob(f"*_{day}.csv"))
    if not files:
        sys.exit("Nessun estratto del giorno: lanciare prima scripts.demo.giornata_12_marzo")
    for f in files:
        at.file_uploader[0].upload(f.name, f.read_bytes(), "text/csv")
    click(at, "Importa e riconcilia")
    print("2. Motore")
    click(page("giornata"), "Esegui il motore")
    print("3. Testi")
    click(page("giornata"), "Genera i testi")
    print("4. Approvazioni")
    at = page("approvazioni")
    if not at.expander:
        sys.exit("Nessuna azione da approvare")
    first = next(e for e in at.expander if e.text_area)  # un sollecito con il testo
    body = first.text_area[0].value
    extra = "Gentili signori,\n\nVi contatteremo anche per telefono."
    first.text_area[0].set_value(body.replace("Gentili signori,", extra, 1))
    click(at, "Salva il testo", first)
    at = page("approvazioni")
    if len(at.expander) > 1:
        click(at, "Rimanda", at.expander[-1])
    while (at := page("approvazioni")).expander:
        click(at, "✅ Approva", at.expander[0])
    print("5. Invio")
    click(page("giornata"), "Ricontrolla e invia")
    print("6. Risposte dei clienti (Simulatore)")
    for index, example in enumerate(["Già pagato", "Contestazione", "Copia fattura", "Promessa"]):
        at = page("simulatore")
        next(s for s in at.selectbox if s.label == "Esempio").set_value(example).run()
        messages = next(s for s in at.selectbox if s.label == "Rispondi al messaggio")
        messages.select_index(index % len(messages.options)).run()
        click(at, "Invia la risposta")
    print("7. Ricevi e classifica")
    click(page("giornata"), "Ricevi e classifica")
    print("8. Avvisi nati dalle risposte (documenti, conferma della promessa)")
    while (at := page("approvazioni")).expander:
        click(at, "✅ Approva", at.expander[0])
    at = page("giornata")
    if not next(b for b in at.button if b.label.startswith("Genera i testi")).disabled:
        click(at, "Genera i testi")
    at = page("giornata")
    if not next(b for b in at.button if b.label.startswith("Ricontrolla e invia")).disabled:
        click(at, "Ricontrolla e invia")
    print("9. Coda delle risposte")
    while (at := page("risposte")).expander:
        e = at.expander[0]
        e.text_input[0].set_value("gestita dalla verifica della Fase 10")
        click(at, "✅ Gestita", e)
    print("10. Coda di riconciliazione")
    while True:
        at = page("riconciliazione")
        items = [e for e in at.expander if e.label.startswith("[")]
        if not items:
            break
        e = items[0]
        if e.label.startswith("[PROPOSTA]"):
            click(at, "✅ Conferma", e)
        else:
            e.text_input[-1].set_value("non paga fatture")
            click(at, "Segna come non pertinente", e)
    print("11. Panoramica")
    at = page("panoramica")
    report(at)
    for label, value in kpis(at):
        print(f"   {label}: {value}")
    print("\nGiornata completa fatta solo dalla dashboard.")


if __name__ == "__main__":
    main()
