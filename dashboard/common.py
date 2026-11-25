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
from pathlib import Path

import streamlit as st
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import CONFIG_DIR, ConfigError, TenantConfig, load_tenant_config
from app.db import database_url, get_session
from app.models import Tenant
from app.sending.transport import SendError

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


def sidebar() -> Ctx:
    """Barra laterale: azienda, data di lavoro, utente. Apre la sessione del database."""
    demo = os.environ.get("SOLLECITO_DB", "main") == "demo"
    database = make_url(database_url()).database or "?"
    st.sidebar.markdown(f"**Database:** `{database}`" + (" — DEMO" if demo else ""))
    slugs = tenant_slugs()
    slug = st.sidebar.selectbox("Azienda", slugs, key="tenant")
    try:
        cfg = load_tenant_config(slug)
    except ConfigError as exc:
        st.error(f"Configurazione di {slug}: {exc}")
        st.stop()
    day = st.sidebar.date_input("Data di lavoro", value=default_day(), key="day",
                                format="DD/MM/YYYY")  # fmt: skip
    user = st.sidebar.text_input("Il tuo nome", key="user",
                                 help="Ogni azione viene registrata con questo nome")  # fmt: skip
    if not user.strip():
        st.sidebar.warning("Scrivi il tuo nome per poter fare azioni.")
    session = SESSION_FACTORY()
    tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
    if tenant is None:
        session.close()
        st.error(f"Azienda {cfg.slug} non presente nel database: importare prima i dati.")
        st.stop()
    return Ctx(session, cfg, tenant, day, user.strip(), demo, database)


def flash() -> None:
    """Mostra l'esito dell'ultima azione (sopravvive al ricaricamento della pagina)."""
    for kind, text in st.session_state.pop("_flash", []):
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
