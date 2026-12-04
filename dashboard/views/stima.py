"""Stima per l'azienda che guarda la demo: tempo risparmiato e liquidità liberata.

I dati dell'azienda si scrivono qui (di partenza: quelli dell'azienda nel database); le
ipotesi e le loro fonti vengono da `config/stima.yaml`. Accanto, quello che il sistema ha
fatto davvero negli ultimi 90 giorni.
"""

from decimal import Decimal
from html import escape

import streamlit as st

from app.reporting.estimate import EstimateConfigError, estimate, load_assumptions, measured
from app.reporting.overview import overview
from dashboard import ui
from dashboard.common import ctx


def _num(value: Decimal, decimals: int = 0) -> str:
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "§").replace(".", ",").replace("§", ".")


def _range(values: tuple[Decimal, ...], pct: bool = False) -> str:
    if pct:
        return " – ".join(f"{_num(v * 100)}%" for v in values)
    return " – ".join(_num(v, 1 if v % 1 else 0) for v in values)


def scenarios_html(rows) -> str:
    """Un riquadro per scenario (prudente, ottimista): le quattro cifre una sotto l'altra."""
    cards = []
    for i, s in enumerate(rows):
        lines = [
            ("Ore risparmiate all'anno", f"{_num(s.hours_saved)} h",
             f"su {_num(s.hours_year)} ore all'anno di incassi e solleciti"),
            ("Giorni di incasso recuperati", _num(s.days_recovered, 1), ""),
            ("Liquidità liberata, una volta", ui.short_eur(s.cash_freed),
             "fatturato di un giorno × giorni recuperati"),
            ("Oneri finanziari risparmiati all'anno", ui.short_eur(s.interest_saved),
             "liquidità liberata × costo del denaro"),
        ]  # fmt: skip
        body = "".join(
            f'<div class="sl-scen-row"><span>{escape(label)}</span><b>{escape(value)}</b>'
            + (f"<small>{escape(note)}</small>" if note else "")
            + "</div>"
            for label, value, note in lines
        )
        tone = " best" if i == len(rows) - 1 and len(rows) > 1 else ""
        cards.append(f'<div class="sl-card sl-scen{tone}"><div class="sl-label">'
                     f"<span>Scenario {escape(s.name)}</span></div>{body}</div>")  # fmt: skip
    return f'<div class="sl-grid sl-fade" style="--cols:{len(rows)}">{"".join(cards)}</div>'


def render() -> None:
    with st.container(key="column"):
        page()


def page() -> None:
    c = ctx()
    ui.header(
        "Stima",
        "Cosa cambia per la vostra azienda.",
        "Tempo risparmiato e liquidità liberata, con ipotesi e fonti dichiarate.",
    )
    try:
        a = load_assumptions()
    except EstimateConfigError as exc:
        st.error(f"Ipotesi non valide: {exc}")
        return
    o = overview(c.session, c.cfg, c.tenant.id, c.day, months=1)
    revenue_default = (o.invoiced_window * Decimal(365) / Decimal(90)).quantize(Decimal(1000))
    delay_default = o.days_late if o.days_late is not None else a["ritardo_medio_settore"].values[0]

    with st.container(key="card-inputs"):
        ui.section("I vostri numeri.", "Cambiali e la stima si aggiorna.")
        col1, col2 = st.columns(2)
        revenue = col1.number_input(
            "Fatturato annuo (€)", min_value=0, step=100_000, value=int(revenue_default),
            help=f"Di partenza: il fatturato degli ultimi 90 giorni di {c.cfg.legal_name}, "
                 "su un anno",
        )  # fmt: skip
        delay = col2.number_input(
            "Ritardo medio di pagamento oggi (giorni oltre la scadenza)", min_value=0.0,
            step=0.5, value=float(delay_default),
            help=f"Settore: {_num(a['ritardo_medio_settore'].values[0], 1)} giorni "
                 f"({a['ritardo_medio_settore'].source})",
        )  # fmt: skip

    rows = estimate(a, Decimal(revenue), Decimal(str(delay)))
    ui.section("In un anno.", "Due scenari: prudente e ottimista.")
    st.html(scenarios_html(rows))

    m = measured(c.session, c.tenant.id, c.day)
    ui.section("Già fatto dal sistema.", f"Dal {m.start:%d/%m/%Y} al {m.end:%d/%m/%Y}.")
    ui.kpis([
        ui.Kpi("Incassi abbinati da solo",
               _num(m.auto_pct, 1) if m.auto_pct is not None else "-", "%",
               f"{m.payments_auto} su {m.payments} incassi dei clienti"),
        ui.Kpi("Preavvisi e solleciti preparati", str(m.messages)),
        ui.Kpi("Telefonate assegnate", str(m.tasks)),
    ])  # fmt: skip

    ui.section("Ipotesi e fonti.", "Dove ci sono due valori: prudente – ottimista.")
    labels = {
        "ore_settimanali": ("Ore a settimana su incassi e solleciti", False),
        "quota_risparmiata": ("Parte di quelle ore che il sistema toglie", True),
        "giorni_recuperati": ("Giorni di ritardo recuperati (obiettivo)", False),
        "settimane_lavorative": ("Settimane lavorative all'anno", False),
        "costo_denaro": ("Costo del denaro", True),
        "ritardo_medio_settore": ("Ritardo medio del settore (giorni)", False),
        "minuti_telefonata": ("Minuti per una telefonata di sollecito (non nel calcolo)", False),
    }
    st.html(ui.table_html(["Ipotesi", "Valore", "Fonte"],
                          [[label, _range(a[key].values, pct), a[key].source]
                           for key, (label, pct) in labels.items()]))  # fmt: skip
    st.html('<div class="sl-hint">È una stima, non una misura: i giorni recuperati sono un '
            "obiettivo da verificare nei primi mesi di servizio. Le ore e gli importi dipendono "
            "dalle ipotesi qui sopra (config/stima.yaml).</div>")  # fmt: skip
