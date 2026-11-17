"""Stima per l'azienda che guarda la demo: tempo risparmiato e liquidità liberata.

I dati dell'azienda si scrivono qui (di partenza: quelli dell'azienda nel database); le
ipotesi e le loro fonti vengono da `config/stima.yaml`. Accanto, quello che il sistema ha
fatto davvero negli ultimi 90 giorni.
"""

from decimal import Decimal

import pandas as pd
import streamlit as st

from app.reporting.estimate import EstimateConfigError, estimate, load_assumptions, measured
from app.reporting.overview import overview
from dashboard.common import ctx


def _num(value: Decimal, decimals: int = 0) -> str:
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "§").replace(".", ",").replace("§", ".")


def _range(values: tuple[Decimal, ...], pct: bool = False) -> str:
    if pct:
        return " – ".join(f"{_num(v * 100)}%" for v in values)
    return " – ".join(_num(v, 1 if v % 1 else 0) for v in values)


def render() -> None:
    c = ctx()
    st.title("Stima per la vostra azienda")
    try:
        a = load_assumptions()
    except EstimateConfigError as exc:
        st.error(f"Ipotesi non valide: {exc}")
        return
    o = overview(c.session, c.cfg, c.tenant.id, c.day, months=1)
    revenue_default = (o.invoiced_window * Decimal(365) / Decimal(90)).quantize(Decimal(1000))
    delay_default = o.days_late if o.days_late is not None else a["ritardo_medio_settore"].values[0]

    st.subheader("I vostri numeri")
    col1, col2 = st.columns(2)
    revenue = col1.number_input(
        "Fatturato annuo (€)", min_value=0, step=100_000, value=int(revenue_default),
        help=f"Di partenza: il fatturato degli ultimi 90 giorni di {c.cfg.legal_name}, su un anno",
    )  # fmt: skip
    delay = col2.number_input(
        "Ritardo medio di pagamento oggi (giorni oltre la scadenza)", min_value=0.0, step=0.5,
        value=float(delay_default),
        help=f"Settore: {_num(a['ritardo_medio_settore'].values[0], 1)} giorni "
             f"({a['ritardo_medio_settore'].source})",
    )  # fmt: skip

    rows = estimate(a, Decimal(revenue), Decimal(str(delay)))
    st.subheader("Cosa cambia in un anno")
    cols = st.columns(len(rows))
    for col, s in zip(cols, rows, strict=True):
        with col:
            st.markdown(f"**Scenario {s.name}**")
            st.metric("Ore risparmiate all'anno", f"{_num(s.hours_saved)} h",
                      help=f"Su {_num(s.hours_year)} ore all'anno dedicate oggi a incassi "
                           "e solleciti")  # fmt: skip
            st.metric("Giorni di incasso recuperati", _num(s.days_recovered, 1))
            st.metric("Liquidità liberata (una volta)", f"{_num(s.cash_freed)} €",
                      help="Fatturato giornaliero × giorni recuperati")  # fmt: skip
            st.metric("Oneri finanziari risparmiati all'anno", f"{_num(s.interest_saved)} €",
                      help="Liquidità liberata × costo del denaro")  # fmt: skip

    m = measured(c.session, c.tenant.id, c.day)
    st.subheader("Cosa ha fatto il sistema negli ultimi 90 giorni")
    k1, k2, k3 = st.columns(3)
    k1.metric("Incassi abbinati senza intervento",
              f"{_num(m.auto_pct, 1)}%" if m.auto_pct is not None else "-",
              help=f"{m.payments_auto} su {m.payments} incassi dei clienti "
                   f"dal {m.start:%d/%m/%Y} al {m.end:%d/%m/%Y}")  # fmt: skip
    k2.metric("Preavvisi e solleciti preparati", m.messages)
    k3.metric("Telefonate assegnate", m.tasks)

    st.subheader("Ipotesi e fonti")
    st.caption("Dove ci sono due valori: prudente – ottimista. Si cambiano in config/stima.yaml.")
    labels = {
        "ore_settimanali": ("Ore a settimana su incassi e solleciti", False),
        "quota_risparmiata": ("Parte di quelle ore che il sistema toglie", True),
        "giorni_recuperati": ("Giorni di ritardo recuperati (obiettivo)", False),
        "settimane_lavorative": ("Settimane lavorative all'anno", False),
        "costo_denaro": ("Costo del denaro", True),
        "ritardo_medio_settore": ("Ritardo medio del settore (giorni)", False),
        "minuti_telefonata": ("Minuti per una telefonata di sollecito (non nel calcolo)", False),
    }
    table = pd.DataFrame(
        [
            {"Ipotesi": label, "Valore": _range(a[key].values, pct), "Fonte": a[key].source}
            for key, (label, pct) in labels.items()
        ]  # fmt: skip
    )
    st.dataframe(table, hide_index=True, width="stretch")
    st.info(
        "È una stima, non una misura: i giorni recuperati sono un obiettivo da verificare "
        "nei primi mesi di servizio. Le ore e gli importi dipendono dalle ipotesi qui sopra."
    )
