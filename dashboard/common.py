"""Parti comuni della dashboard: contesto (azienda, data di lavoro, utente), formati, azioni.

Ogni pagina riceve un `Ctx` con una sessione del database aperta per questa esecuzione dello
script; le azioni passano da `act`, che fa commit, mostra l'esito e in caso di errore annulla
tutto. Il testo scritto dai clienti si mostra solo con `untrusted` (testo semplice).
"""

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from html import escape
from pathlib import Path

import streamlit as st
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import CONFIG_DIR, ConfigError, TenantConfig, load_tenant_config
from app.db import database_url, get_session
from app.models import (
    Tenant,
)
from app.reporting.pending import Pending
from app.reporting.pending import pending as count_pending
from app.sending.transport import SendError
from dashboard import ui

# Sostituibile nei test (sessione del database di test).
SESSION_FACTORY: Callable[[], Session] = get_session

HOLD_LABELS = {
    "dispute": "contestazione",
    "agreement": "accordo",
    "excluded": "escluso",
    "other": "altro",
    "payment_claimed": "dichiara di aver pagato",
    "under_review": "risposta in valutazione",
    "spam_complaint": "segnalato come spam",
}
CATEGORY_LABELS = {
    "gia_pagato": "già pagato",
    "promessa": "promessa",
    "contestazione": "contestazione",
    "richiesta_documenti": "richiesta documenti",
    "contatto_errato": "contatto sbagliato",
    "dilazione": "dilazione",
    "risposta_automatica": "risposta automatica",
    "altro": "altro",
}


@dataclass
class Ctx:
    session: Session
    cfg: TenantConfig
    tenant: Tenant
    day: date
    user: str
    demo: bool
    database: str

    @property
    def can_act(self) -> bool:
        return bool(self.user.strip())


def eur(value: Decimal | int | float | None) -> str:
    if value is None:
        return "-"
    text = f"{Decimal(value):,.2f}"
    return text.replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def default_day() -> date:
    raw = os.environ.get("SOLLECITO_OGGI")
    return date.fromisoformat(raw) if raw else date.today()


def tenant_slugs() -> list[str]:
    return sorted(p.stem for p in Path(CONFIG_DIR).glob("*.yaml"))


def _company_name(slug: str) -> str:
    try:
        return load_tenant_config(slug).legal_name
    except ConfigError:
        return slug


def sidebar(header=None, footer=None) -> Ctx:
    """Barra laterale: marchio (in `header`), azienda (in `footer`), data di lavoro, utente.

    Apre la sessione del database. Il menu delle pagine lo mette `app.py` tra le due parti.
    """
    demo = os.environ.get("SOLLECITO_DB", "main") == "demo"
    database = make_url(database_url()).database or "?"
    top = header if header is not None else st.sidebar
    top.html(ui.brand_html(demo))
    session = SESSION_FACTORY()
    in_db = set(session.scalars(select(Tenant.slug)))
    slugs = [s for s in tenant_slugs() if s in in_db] or tenant_slugs()
    if not slugs:
        session.close()
        st.error("Nessuna azienda configurata in config/tenants.")
        st.stop()
    if len(slugs) > 1:
        slug = top.selectbox("Azienda", slugs, key="tenant", format_func=_company_name)
    else:
        slug = slugs[0]
    try:
        cfg = load_tenant_config(slug)
    except ConfigError as exc:
        session.close()
        st.error(f"Configurazione di {slug}: {exc}")
        st.stop()
    if len(slugs) == 1:
        (footer if footer is not None else top).html(ui.company_html(cfg.legal_name))
    day = st.sidebar.date_input("Data di lavoro", value=default_day(), key="day",
                                format="DD/MM/YYYY")  # fmt: skip
    user = st.sidebar.text_input("Il tuo nome", key="user",
                                 help="Ogni azione viene registrata con questo nome")  # fmt: skip
    if not user.strip():
        st.sidebar.warning("Scrivi il tuo nome per poter fare azioni.")
    tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
    if tenant is None:
        session.close()
        st.error(f"Azienda {cfg.slug} non presente nel database: importare prima i dati.")
        st.stop()
    return Ctx(session, cfg, tenant, day, user.strip(), demo, database)


def pending(c: Ctx) -> Pending:
    """Le cose che aspettano una persona: le righe della pagina Oggi."""
    return count_pending(c.session, c.cfg, c.tenant, c.day)


def flash() -> None:
    """Mostra l'esito dell'ultima azione (sopravvive al ricaricamento della pagina)."""
    messages = st.session_state.pop("_flash", [])
    if not messages:
        return
    with st.container(key="flash"):
        for kind, text in messages:
            (st.success if kind == "ok" else st.error)(text)


def act(ctx: Ctx, fn: Callable[[], object], ok: str | Callable[[object], str]) -> bool:
    """Esegue un'azione di una persona: commit e messaggio, o annulla e mostra l'errore."""
    if not ctx.can_act:
        st.error("Scrivi il tuo nome nella barra laterale.")
        return False
    try:
        result = fn()
        ctx.session.commit()
    except (ValueError, SendError, SQLAlchemyError) as exc:
        ctx.session.rollback()
        st.session_state.setdefault("_flash", []).append(("err", f"Non fatto: {exc}"))
        st.rerun()
        return False
    text = ok(result) if callable(ok) else ok
    st.session_state.setdefault("_flash", []).append(("ok", text))
    st.rerun()
    return True


def untrusted(text: str | None) -> None:
    """Testo scritto da terzi (email dei clienti): solo testo semplice, mai markdown/HTML."""
    st.code(text or "", language=None, wrap_lines=True)


def ctx() -> Ctx:
    return st.session_state["_ctx"]


# --- schede una alla volta (Approvazioni, Riconciliazione, Risposte, Anomalie) ---------------


def back_to_today() -> None:
    """«← Oggi» in cima alle pagine di lavoro, che non sono nel menu."""
    page = st.session_state.get("_pages", {}).get("oggi")
    if page is not None:
        with st.container(key="back"):
            st.page_link(page, label="← Oggi")


def all_done() -> None:
    page = st.session_state.get("_pages", {}).get("oggi")
    if page is not None:
        with st.container(key="cta-done"):
            st.page_link(page, label="Torna a Oggi →")


def pager(slug: str, n: int, label: str) -> int | None:
    """Barra sopra la scheda: «Da approvare · 1 di 3» e i trattini, «Vedi tutte» a destra.

    Restituisce la posizione della scheda da mostrare, o None se si vedono tutte. Dopo
    un'azione la scheda esce dalla coda e al suo posto arriva la successiva."""
    pos_key = f"pos-{slug}"
    pos = max(0, min(st.session_state.get(pos_key, 0), n - 1))
    st.session_state[pos_key] = pos
    with st.container(key=f"pager-{slug}"):
        left, right = st.columns([3, 1], vertical_alignment="center")
        every = right.toggle("Vedi tutte", key=f"all-{slug}") if n > 1 else False
        if every:
            left.html(f'<div class="sl-pager"><span>{escape(label)} · tutte e {n}</span></div>')
            return None
        dots = "".join(f'<i class="{"on" if i == pos else ""}"></i>' for i in range(min(n, 12)))
        left.html(f'<div class="sl-pager"><span>{escape(label)} · <b>{pos + 1} di {n}</b>'
                  f'</span><span class="sl-dots">{dots}</span></div>')  # fmt: skip
    return pos


def pager_nav(slug: str, n: int, pos: int | None) -> None:
    """Sotto la scheda: torna alla precedente o salta alla successiva senza decidere."""
    if pos is None or n < 2:
        return

    def move(step: int) -> None:
        st.session_state[f"pos-{slug}"] = pos + step

    with st.container(key=f"nav-{slug}"):
        back, _, skip = st.columns([1, 2.5, 1])
        back.button("← Precedente", key=f"prev-{slug}", disabled=pos == 0, on_click=move,
                    args=(-1,), width="stretch")  # fmt: skip
        skip.button("Salta →", key=f"next-{slug}", disabled=pos >= n - 1, on_click=move,
                    args=(1,), width="stretch")  # fmt: skip
