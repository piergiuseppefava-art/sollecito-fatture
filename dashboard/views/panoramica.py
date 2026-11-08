"""Panoramica per il titolare: quanto denaro è fermo, da quanto, presso chi."""

from decimal import Decimal

import altair as alt
import pandas as pd
import streamlit as st

from app.reporting.overview import UNDATED, overview
from dashboard.common import ctx, eur

BLUE, ORANGE = "#2a78d6", "#eb6834"  # serie 1 e 2 della tavolozza validata


def bucket_name(label: str) -> str:
    if label.startswith("oltre_"):
        return f"oltre {label.removeprefix('oltre_')} giorni"
    return f"{label} giorni"


def render() -> None:
    c = ctx()
    st.title("Panoramica")
    st.caption(f"{c.cfg.legal_name} — situazione al {c.day:%d/%m/%Y}")
    with st.spinner("Calcolo…"):
        o = overview(c.session, c.cfg, c.tenant.id, c.day)

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Scaduto", eur(o.overdue), help="Rate scadute e non pagate (residuo)")
    k2.metric("A scadere", eur(o.not_due))
    k3.metric("Clienti con scaduto", o.customers_overdue)
    share = o.overdue / o.open_total * 100 if o.open_total else Decimal(0)
    k4.metric("Quota scaduta dei crediti", f"{share:.1f}%".replace(".", ","))

    d1, d2, d3 = st.columns(3)
    d1.metric("DSO", f"{o.dso} giorni".replace(".", ",") if o.dso is not None else "-",
              help="Crediti aperti / fatturato degli ultimi 90 giorni × 90: quanti giorni "
                   f"di fatturato sono ancora da incassare (fatturato 90 gg: "
                   f"{eur(o.invoiced_window)})")  # fmt: skip
    d2.metric("Giorni medi di incasso",
              f"{o.days_to_pay} giorni".replace(".", ",") if o.days_to_pay is not None else "-",
              help="Fatture saldate negli ultimi 90 giorni: media dei giorni tra emissione e "
                   f"ultimo pagamento ({o.paid_invoices_window} fatture)")  # fmt: skip
    d3.metric("Ritardo medio sulla scadenza",
              f"{o.days_late} giorni".replace(".", ",") if o.days_late is not None else "-",
              help="Stesse fatture: giorni oltre la scadenza (0 se pagate in tempo)")  # fmt: skip
    if o.undated or o.unapplied_credit:
        st.caption(f"Rate senza scadenza: {eur(o.undated)} · note di credito da attribuire: "
                   f"{eur(o.unapplied_credit)}")  # fmt: skip

    left, right = st.columns(2)
    with left:
        st.subheader("Scaduto per anzianità")
        rows = [{"fascia": bucket_name(k), "importo": float(v), "euro": eur(v)}
                for k, v in o.buckets.items() if k != UNDATED]  # fmt: skip
        df = pd.DataFrame(rows)
        order = list(df["fascia"])
        bars = alt.Chart(df).mark_bar(color=BLUE, cornerRadiusEnd=4, size=26).encode(
            x=alt.X("importo:Q", title="€", axis=alt.Axis(format="~s", grid=True)),
            y=alt.Y("fascia:N", sort=order, title=None),
            tooltip=[alt.Tooltip("fascia:N", title="Ritardo"),
                     alt.Tooltip("euro:N", title="Scaduto")],
        )  # fmt: skip
        labels = bars.mark_text(align="left", dx=4, color="gray").encode(text="euro:N")
        st.altair_chart((bars + labels).properties(height=220), use_container_width=True)
    with right:
        st.subheader("Primi 10 clienti per scaduto")
        top = pd.DataFrame([
            {"Cliente": b.legal_name, "Codice": b.erp_code or "",
             "Scaduto": float(b.overdue), "Ritardo max (gg)": b.max_days_overdue}
            for b in o.top
        ])  # fmt: skip
        if top.empty:
            st.info("Nessun cliente con scaduto.")
        else:
            st.dataframe(top, hide_index=True, use_container_width=True, column_config={
                "Scaduto": st.column_config.ProgressColumn(
                    "Scaduto (€)", format="%.0f", min_value=0,
                    max_value=float(top["Scaduto"].max())),
            })  # fmt: skip

    st.subheader("Andamento mese per mese")
    if not o.trend:
        st.info("Nessun dato.")
        return
    months = [p.month.strftime("%m/%Y") for p in o.trend]
    flows = pd.DataFrame(
        [{"mese": m, "serie": "Fatturato", "importo": float(p.invoiced), "euro": eur(p.invoiced)}
         for m, p in zip(months, o.trend, strict=True)]
        + [{"mese": m, "serie": "Incassato", "importo": float(p.collected),
            "euro": eur(p.collected)} for m, p in zip(months, o.trend, strict=True)]
    )  # fmt: skip
    a, b = st.columns(2)
    with a:
        st.caption("Fatturato e incassato nel mese")
        chart = alt.Chart(flows).mark_bar(cornerRadiusEnd=4).encode(
            x=alt.X("mese:N", sort=months, title=None),
            xOffset=alt.XOffset("serie:N"),
            y=alt.Y("importo:Q", title="€", axis=alt.Axis(format="~s")),
            color=alt.Color("serie:N", scale=alt.Scale(domain=["Fatturato", "Incassato"],
                            range=[BLUE, ORANGE]), legend=alt.Legend(orient="top", title=None)),
            tooltip=[alt.Tooltip("mese:N", title="Mese"), alt.Tooltip("serie:N", title=""),
                     alt.Tooltip("euro:N", title="Importo")],
        ).properties(height=260)  # fmt: skip
        st.altair_chart(chart, use_container_width=True)
    with b:
        st.caption("Scaduto a fine mese")
        overdue = pd.DataFrame([{"mese": m, "importo": float(p.overdue_end),
                                 "euro": eur(p.overdue_end)}
                                for m, p in zip(months, o.trend, strict=True)])  # fmt: skip
        line = alt.Chart(overdue).mark_line(color=BLUE, strokeWidth=2).encode(
            x=alt.X("mese:N", sort=months, title=None),
            y=alt.Y("importo:Q", title="€", axis=alt.Axis(format="~s")),
        )  # fmt: skip
        points = line.mark_point(color=BLUE, filled=True, size=70).encode(
            tooltip=[alt.Tooltip("mese:N", title="Mese"), alt.Tooltip("euro:N", title="Scaduto")]
        )
        st.altair_chart((line + points).properties(height=260), use_container_width=True)
    with st.expander("Tabella dei mesi"):
        st.dataframe(pd.DataFrame([
            {"Mese": m, "Fatturato": eur(p.invoiced), "Incassato": eur(p.collected),
             "Scaduto a fine mese": eur(p.overdue_end)}
            for m, p in zip(months, o.trend, strict=True)
        ]), hide_index=True, use_container_width=True)  # fmt: skip
