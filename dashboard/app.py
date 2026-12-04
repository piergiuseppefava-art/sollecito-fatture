"""Dashboard del servizio di sollecito (Fase 10).

    uv run streamlit run dashboard/app.py
    SOLLECITO_DB=demo SOLLECITO_OGGI=2026-03-12 uv run streamlit run dashboard/app.py

Si apre su Oggi: le cose da fare in ordine, ognuna con il pulsante che la fa o porta a farla.
Nel menu solo Oggi, Clienti, Andamento e Stima; le pagine di lavoro (Approvazioni,
Riconciliazione, Risposte, Anomalie) si aprono dalle righe di Oggi.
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
    andamento,
    anomalie,
    approvazioni,
    clienti,
    oggi,
    riconciliazione,
    risposte,
    simulatore,
    stima,
)

st.set_page_config(page_title="Sollecito", page_icon=":material/receipt_long:", layout="wide")
ui.inject_style()

# Barra laterale, dall'alto: marchio, menu, azienda, data di lavoro e nome.
header = st.sidebar.container(key="brand")
menu = st.sidebar.container(key="menu")
footer = st.sidebar.container(key="company")
ctx = common.sidebar(header, footer)
st.session_state["_ctx"] = ctx

MENU = [  # indirizzo, pagina, titolo, icona
    ("oggi", oggi, "Oggi", "today"),
    ("clienti", clienti, "Clienti", "groups"),
    ("andamento", andamento, "Andamento", "monitoring"),
    ("stima", stima, "Stima", "calculate"),
]
WORK = [  # pagine che si aprono dalle righe di Oggi, fuori dal menu
    ("approvazioni", approvazioni, "Approvazioni", "task_alt"),
    ("riconciliazione", riconciliazione, "Riconciliazione", "sync_alt"),
    ("risposte", risposte, "Risposte", "forum"),
    ("anomalie", anomalie, "Anomalie", "report"),
]
pages = {
    slug: st.Page(view.render, title=title, url_path=slug, icon=f":material/{icon}:",
                  default=slug == "oggi")
    for slug, view, title, icon in MENU + WORK
}  # fmt: skip
if ctx.demo:
    pages["simulatore"] = st.Page(simulatore.render, title="Simulatore di risposte",
                                  url_path="simulatore", icon=":material/science:")  # fmt: skip
st.session_state["_pages"] = pages  # per i collegamenti tra pagine
nav = st.navigation(list(pages.values()), position="hidden")

todo = oggi.count_todo(ctx)
with menu:
    for slug, _, title, _ in MENU:
        n = todo if slug == "oggi" else 0
        st.page_link(pages[slug], label=f"{title} :orange-badge[{n}]" if n else title)
    if ctx.demo:
        with st.container(key="menu-demo"):
            st.page_link(pages["simulatore"], label="Simulatore :gray-badge[demo]")

try:
    common.flash()
    nav.run()
finally:
    ctx.session.close()
