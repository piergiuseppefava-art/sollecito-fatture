"""Dashboard del servizio di sollecito (Fase 10).

    uv run streamlit run dashboard/app.py
    SOLLECITO_DB=demo SOLLECITO_OGGI=2026-03-12 uv run streamlit run dashboard/app.py

Per l'addetto amministrativo (le code di ogni giorno) e per il titolare (la panoramica).
Ogni azione di una persona finisce in `events` con il nome scritto nella barra laterale.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # streamlit aggiunge solo la cartella dello script
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from dashboard import common, ui  # noqa: E402
from dashboard.views import (  # noqa: E402
    anomalie,
    approvazioni,
    clienti,
    giornata,
    panoramica,
    riconciliazione,
    risposte,
    simulatore,
    stima,
)

st.set_page_config(page_title="Sollecito", page_icon=":material/receipt_long:", layout="wide")
ui.inject_style()

# Barra laterale, dall'alto: marchio e azienda, menu delle pagine, data di lavoro e nome.
header = st.sidebar.container(key="brand")
menu = st.sidebar.container(key="menu")
ctx = common.sidebar(header)
st.session_state["_ctx"] = ctx

PAGES = [  # indirizzo, pagina, titolo, icona, conteggio da mostrare accanto (Pending)
    ("panoramica", panoramica, "Panoramica", "space_dashboard", None),
    ("giornata", giornata, "Giornata", "today", "statements"),
    ("approvazioni", approvazioni, "Approvazioni", "task_alt", "approvals"),
    ("riconciliazione", riconciliazione, "Riconciliazione", "sync_alt", "reconciliation"),
    ("risposte", risposte, "Risposte", "forum", "replies"),
    ("clienti", clienti, "Clienti", "groups", None),
    ("anomalie", anomalie, "Anomalie", "report", "anomalies"),
    ("stima", stima, "Stima", "monitoring", None),
]
pages = {
    slug: st.Page(view.render, title=title, url_path=slug, icon=f":material/{icon}:",
                  default=slug == "panoramica")
    for slug, view, title, icon, _ in PAGES
}  # fmt: skip
if ctx.demo:
    pages["simulatore"] = st.Page(simulatore.render, title="Simulatore di risposte",
                                  url_path="simulatore", icon=":material/science:")  # fmt: skip
st.session_state["_pages"] = pages  # per i collegamenti tra pagine
nav = st.navigation(list(pages.values()), position="hidden")

todo = common.pending(ctx)
with menu:
    for slug, _, title, _, key in PAGES:
        n = getattr(todo, key) if key else 0
        st.page_link(pages[slug], label=f"{title} :orange-badge[{n}]" if n else title)
    if ctx.demo:
        with st.container(key="menu-demo"):
            st.page_link(pages["simulatore"], label="Simulatore :gray-badge[demo]")

try:
    common.flash()
    nav.run()
finally:
    ctx.session.close()
