"""Panoramica per il titolare: quanto denaro è fermo, da quanto, presso chi, cosa c'è da fare."""

from datetime import date
from decimal import Decimal

import altair as alt
import pandas as pd
import streamlit as st
from sqlalchemy import func, select

from app.models import Customer
from app.reporting.overview import UNDATED, Overview, overview
from dashboard import ui
from dashboard.common import Pending, ctx, eur, pending

BLUE, AMBER, GREY = "#5B7BFF", "#F0894A", "rgba(255,255,255,0.18)"
SHORT_MONTHS = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]


def bucket_name(label: str) -> str:
    if label.startswith("oltre_"):
        return f"oltre {label.removeprefix('oltre_')} giorni"
    return f"{label} giorni"


def bucket_start(label: str) -> int:
    """Primo giorno di ritardo della fascia: «31-60» → 31, «oltre_90» → 91."""
    if label.startswith("oltre_"):
        return int(label.removeprefix("oltre_")) + 1
    return int(label.split("-")[0])


def old_share(o: Overview, days: int = 60) -> Decimal | None:
    """Quota dello scaduto con più di `days` giorni di ritardo (se le fasce lo permettono)."""
    dated = {k: v for k, v in o.buckets.items() if k != UNDATED}
    if not o.overdue or all(bucket_start(k) != days + 1 for k in dated):
        return None
    return sum((v for k, v in dated.items() if bucket_start(k) > days), Decimal(0)) / o.overdue


def days(value: Decimal | None) -> tuple[str, str]:
    return (ui.num(value, 1), "giorni") if value is not None else ("-", "")


def todo_items(p: Pending) -> list[ui.Todo]:
    def item(n: int, one: str, many: str, what: str, done: str) -> ui.Todo:
        if not n:
            return ui.Todo(done, "", "ok")
        return ui.Todo(f"{n} {one if n == 1 else many}", what, "warn")

    return [
        item(p.statements, "estratto conto", "estratti conto", "da aggiornare a oggi",
             "Estratti conto aggiornati"),
        item(p.reconciliation, "movimento", "movimenti", "da verificare",
             "Coda di riconciliazione vuota"),
        item(p.approvals, "azione", "azioni", "da approvare", "Niente da approvare"),
        item(p.replies, "risposta", "risposte", "da leggere", "Nessuna risposta in attesa"),
    ]  # fmt: skip


def render() -> None:
    c = ctx()
    with st.spinner("Calcolo…"):
        o = overview(c.session, c.cfg, c.tenant.id, c.day)
        p = pending(c)
        customers = c.session.scalar(
            select(func.count(Customer.id)).where(Customer.tenant_id == c.tenant.id)
        )

    rest = (f"{ui.short_eur(o.overdue, word=True)} aspettano di essere incassati."
            if o.overdue else "Nessuna fattura scaduta da incassare.")  # fmt: skip
    head, cta = st.columns([2.8, 1], vertical_alignment="bottom")
    with head:
        # Con una data di lavoro diversa da oggi (demo, prove) l'ora vera non c'entra.
        hello = ui.greeting() if c.day == date.today() else "Buongiorno."
        ui.header(f"Panoramica · {ui.long_date(c.day)}", hello, rest)
    giornata = st.session_state.get("_pages", {}).get("giornata")
    if giornata is not None:
        with cta, st.container(key="cta"):
            st.page_link(giornata, label="Inizia la giornata →")

    ui.todo(todo_items(p))

    share = o.overdue / o.open_total * 100 if o.open_total else Decimal(0)
    old = old_share(o)
    overdue, overdue_unit = ui.money(o.overdue)
    not_due, not_due_unit = ui.money(o.not_due)
    st.html('<div style="height:20px"></div>')
    ui.kpis([
        ui.Kpi("Scaduto", overdue, overdue_unit, "rate scadute e non pagate",
               pill=f"{ui.num(old * 100)}% oltre 60 gg" if old else "", tone="warn",
               help="Rate scadute e non pagate (residuo)"),
        ui.Kpi("A scadere", not_due, not_due_unit, "crediti non ancora scaduti"),
        ui.Kpi("Clienti con scaduto", str(o.customers_overdue), note=f"su {customers} clienti"),
        ui.Kpi("Quota scaduta", ui.num(share, 1), "%", "dei crediti aperti"),
    ])  # fmt: skip
    ui.kpis([
        ui.Kpi("DSO", *days(o.dso), "giorni di fatturato ancora da incassare",
               help="Crediti aperti / fatturato degli ultimi 90 giorni × 90 (fatturato 90 gg: "
                    f"{eur(o.invoiced_window)})"),
        ui.Kpi("Giorni medi di incasso", *days(o.days_to_pay), "dalla fattura al pagamento",
               help="Fatture saldate negli ultimi 90 giorni: media dei giorni tra emissione e "
                    f"ultimo pagamento ({o.paid_invoices_window} fatture)"),
        ui.Kpi("Ritardo medio", *days(o.days_late), "oltre la scadenza",
               help="Stesse fatture: giorni oltre la scadenza (0 se pagate in tempo)"),
    ])  # fmt: skip
    if o.undated or o.unapplied_credit:
        st.caption(f"Rate senza scadenza: {eur(o.undated)} · note di credito da attribuire: "
                   f"{eur(o.unapplied_credit)}")  # fmt: skip

    left, right = st.columns([1, 1.5])
    with left, st.container(key="card-aging", height="stretch"):
        ui.section("Scaduto per anzianità.", "Più è vecchio, più è difficile.")
        st.html(ui.bars_html([(bucket_name(k), v) for k, v in o.buckets.items()
                              if k != UNDATED]))  # fmt: skip
        if old:
            st.html(f'<p class="sl-note sl-big">Il <b>{ui.num(old * 100)}%</b> dello scaduto ha '
                    "più di 60 giorni di ritardo.</p>")  # fmt: skip
    with right, st.container(key="card-top", height="stretch"):
        ui.section("Chi deve di più.", f"Primi {min(len(o.top), 6)} clienti.")
        if not o.top:
            st.info("Nessun cliente con scaduto.")
        else:
            st.html(ui.ranking_html([(b.legal_name, b.erp_code or "", b.overdue,
                                      b.max_days_overdue) for b in o.top[:6]]))  # fmt: skip

    with st.container(key="card-trend"):
        ui.section("Mese per mese.", "Fatturato, incassato e scaduto a fine mese.")
        if not o.trend:
            st.info("Nessun dato.")
            return
        trend_chart(o)
        last = o.trend[-1].month
        if (last.year, last.month) == (c.day.year, c.day.month):
            st.caption(f"{SHORT_MONTHS[last.month - 1]}: fino al {c.day:%d/%m}.")
        with st.expander("Tabella dei mesi"):
            st.dataframe(pd.DataFrame([
                {"Mese": f"{m.month:%m/%Y}", "Fatturato": eur(m.invoiced),
                 "Incassato": eur(m.collected), "Scaduto a fine mese": eur(m.overdue_end)}
                for m in o.trend
            ]), hide_index=True, width="stretch")  # fmt: skip


def trend_chart(o: Overview) -> None:
    """Barre di fatturato e incassato, linea dello scaduto a fine mese (stesso asse in €)."""
    months = [SHORT_MONTHS[p.month.month - 1] for p in o.trend]
    rows = []
    for m, p in zip(months, o.trend, strict=True):
        full = f"{p.month:%m/%Y}"
        rows += [
            {"mese": m, "intero": full, "serie": "Fatturato", "importo": float(p.invoiced),
             "euro": eur(p.invoiced)},
            {"mese": m, "intero": full, "serie": "Incassato", "importo": float(p.collected),
             "euro": eur(p.collected)},
            {"mese": m, "intero": full, "serie": "Scaduto a fine mese",
             "importo": float(p.overdue_end), "euro": eur(p.overdue_end)},
        ]  # fmt: skip
    df = pd.DataFrame(rows)
    color = alt.Color("serie:N", scale=alt.Scale(
        domain=["Fatturato", "Incassato", "Scaduto a fine mese"], range=[GREY, BLUE, AMBER]),
        legend=alt.Legend(orient="top", title=None, symbolType="square"))  # fmt: skip
    x = alt.X("mese:N", sort=months, title=None, axis=alt.Axis(labelAngle=0))
    millions = ("datum.value == 0 ? '0' : "
                "replace(format(datum.value / 1000000, '.1~f'), '.', ',') + ' mln'")  # fmt: skip
    y = alt.Y("importo:Q", title=None, axis=alt.Axis(labelExpr=millions, tickCount=5))
    tip = [alt.Tooltip("intero:N", title="Mese"), alt.Tooltip("serie:N", title=""),
           alt.Tooltip("euro:N", title="Importo")]  # fmt: skip
    flows = (
        alt.Chart(df[df.serie != "Scaduto a fine mese"])
        .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4, size=14)
        .encode(x=x, xOffset=alt.XOffset("serie:N"), y=y, color=color, tooltip=tip)
    )
    debt = alt.Chart(df[df.serie == "Scaduto a fine mese"]).encode(x=x, y=y, color=color)
    line = debt.mark_line(strokeWidth=2.5) + debt.mark_point(filled=True, size=55, opacity=1
                                                              ).encode(tooltip=tip)  # fmt: skip
    chart = (
        (flows + line)
        .properties(height=280, background="transparent")
        .configure(font="Onest")
        .configure_view(strokeWidth=0)
        .configure_axis(labelColor="#5E6576", gridColor="rgba(255,255,255,0.05)", domain=False,
                        ticks=False, labelFontSize=11, labelPadding=8)
        .configure_legend(labelColor="#99A0B0", labelFontSize=13)
    )  # fmt: skip
    st.altair_chart(chart, width="stretch")
