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

from dashboard import common  # noqa: E402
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

st.set_page_config(page_title="Sollecito", page_icon="📬", layout="wide")

ctx = common.sidebar()
st.session_state["_ctx"] = ctx
pages = [
    st.Page(panoramica.render, title="Panoramica", url_path="panoramica", default=True),
    st.Page(giornata.render, title="Giornata", url_path="giornata"),
    st.Page(approvazioni.render, title="Approvazioni", url_path="approvazioni"),
    st.Page(riconciliazione.render, title="Riconciliazione", url_path="riconciliazione"),
    st.Page(risposte.render, title="Risposte", url_path="risposte"),
    st.Page(clienti.render, title="Clienti", url_path="clienti"),
    st.Page(anomalie.render, title="Anomalie", url_path="anomalie"),
    st.Page(stima.render, title="Stima", url_path="stima"),
]
if ctx.demo:
    pages.append(st.Page(simulatore.render, title="Simulatore (demo)", url_path="simulatore"))
try:
    common.flash()
    st.navigation(pages).run()
finally:
    ctx.session.close()
