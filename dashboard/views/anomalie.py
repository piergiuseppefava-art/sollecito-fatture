"""Anomalie di importazione: da segnare come risolte, e controlli sui dati attuali."""

import streamlit as st
from sqlalchemy import select

from app.importers.report import build_report, resolve_issue
from app.models import Customer, ImportIssue
from dashboard.common import act, ctx


def render() -> None:
    c = ctx()
    st.title("Anomalie")
    st.caption("Anomalie trovate nei file importati: si segnano risolte quando sono sistemate "
               "(nel gestionale o qui). I controlli sui dati attuali spariscono da soli quando "
               "il dato viene corretto.")  # fmt: skip
    issues = c.session.execute(
        select(ImportIssue, Customer.legal_name)
        .outerjoin(Customer, Customer.id == ImportIssue.customer_id)
        .where(ImportIssue.tenant_id == c.tenant.id, ImportIssue.resolved_at.is_(None))
        .order_by(ImportIssue.severity, ImportIssue.code, ImportIssue.id)
    ).all()
    st.subheader(f"Dai file importati: {len(issues)} aperte")
    codes = sorted({i.code for i, _ in issues})
    chosen = st.multiselect("Filtra per tipo", codes)
    for issue, name in issues:
        if chosen and issue.code not in chosen:
            continue
        icon = {"error": "🔴", "warning": "🟠"}.get(issue.severity, "🔵")
        with st.expander(f"{icon} {issue.code} — {name or 'nessun cliente'} — "
                         f"{issue.details.get('documento', '')}"):  # fmt: skip
            st.text(issue.message)
            st.caption(f"Anomalia {issue.id} · {issue.source_ref or ''} "
                       f"{issue.details.get('file', '')}")  # fmt: skip
            with st.form(f"res{issue.id}"):
                note = st.text_input("Cosa è stato fatto")
                if st.form_submit_button("Segna come risolta", disabled=not c.can_act):
                    act(
                        c,
                        lambda i=issue, n=note: resolve_issue(c.session, c.tenant, i.id, c.user, n),
                        f"Anomalia {issue.id} risolta",
                    )

    st.subheader("Controlli sui dati attuali")
    stored = {i.code for i, _ in issues}
    live = [line for line in build_report(c.session, c.cfg, c.tenant) if line.code not in stored]
    if not live:
        st.success("Nessun problema.")
    else:
        st.dataframe([{"Gravità": x.severity, "Tipo": x.code, "Cliente": x.customer_name,
                       "Documento": x.document, "Messaggio": x.message} for x in live],
                     hide_index=True, use_container_width=True)  # fmt: skip
