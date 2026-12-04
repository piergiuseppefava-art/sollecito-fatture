"""Anomalie di importazione: da segnare come risolte, e controlli sui dati attuali."""

from html import escape

import streamlit as st
from sqlalchemy import select

from app.importers.report import build_report, resolve_issue
from app.models import Customer, ImportIssue
from dashboard import ui
from dashboard.common import act, back_to_today, ctx, pager, pager_nav

SEVERITY = {"error": ("errore", "warn"), "warning": ("da controllare", "info")}


def code_label(code: str) -> str:
    """«scadenza_non_plausibile» → «Scadenza non plausibile»."""
    return code.replace("_", " ").capitalize()


def issue_html(issue: ImportIssue, name: str | None) -> str:
    label, tone = SEVERITY.get(issue.severity, (issue.severity, ""))
    doc = issue.details.get("documento", "")
    head = " · ".join(x for x in (name or "nessun cliente", f"documento {doc}" if doc else "") if x)
    where = f"file {issue.details['file']}" if issue.details.get("file") else ""
    return (f'<div class="sl-issue"><div class="sl-issue-head">{ui.pill_html(label, tone)}'
            f"<b>{escape(head)}</b></div><div>{escape(issue.message)}</div>"
            + (f'<div class="sl-item-meta">{escape(where)}</div>' if where else "")
            + "</div>")  # fmt: skip


def render() -> None:
    c = ctx()
    issues = c.session.execute(
        select(ImportIssue, Customer.legal_name)
        .outerjoin(Customer, Customer.id == ImportIssue.customer_id)
        .where(ImportIssue.tenant_id == c.tenant.id, ImportIssue.resolved_at.is_(None))
        .order_by(ImportIssue.severity, ImportIssue.code, ImportIssue.id)
    ).all()
    n = len(issues)
    eyebrow = f"Anomalie · {ui.long_date(c.day)}"
    with st.container(key="column"):
        back_to_today()
        if n:
            ui.header(
                eyebrow,
                f"{n} {'anomalia' if n == 1 else 'anomalie'} da controllare.",
                "Controlla e segna risolta.",
            )
        else:
            ui.header(eyebrow, "Nessuna anomalia aperta.", "I file importati sono in ordine.")
        ui.need_name(c)
        if n:
            pos = pager("anomalie", n, "Da controllare")
            for issue, name in issues if pos is None else [issues[pos]]:
                show_issue(c, issue, name, more=n > 1)
            pager_nav("anomalie", n, pos)
        live_checks(c, issues)


def show_issue(c, issue: ImportIssue, name: str | None, more: bool) -> None:
    with st.container(key=f"card-issue{issue.id}"):
        ui.section(f"{code_label(issue.code)}.")
        st.html(issue_html(issue, name))
        with st.form(f"res{issue.id}"):
            note = st.text_input("Cosa è stato fatto", key=f"resnote{issue.id}")
            label = "✅ Risolta, passa alla prossima" if more else "✅ Risolta"
            if st.form_submit_button(label, disabled=not c.can_act, key=f"resbtn{issue.id}",
                                     type="primary"):  # fmt: skip
                act(c, lambda: resolve_issue(c.session, c.tenant, issue.id, c.user, note),
                    f"Anomalia {issue.id} risolta")  # fmt: skip


def live_checks(c, issues) -> None:
    """Controlli sui dati attuali: spariscono da soli quando il dato viene corretto."""
    stored = {i.code for i, _ in issues}
    live = [line for line in build_report(c.session, c.cfg, c.tenant) if line.code not in stored]
    ui.section("Controlli sui dati di oggi.", "Spariscono da soli quando il dato viene corretto.")
    if not live:
        st.html(ui.chips_html([("✓", "nessun problema nei dati attuali", "ok")]))
    else:
        docs = any(x.document for x in live)  # colonna solo se serve
        st.html(ui.table_html(
            ["Tipo", "Cliente", *(["Documento"] if docs else []), "Cosa fare"],
            [[code_label(x.code), x.customer_name, *([x.document] if docs else []), x.message]
             for x in live]))  # fmt: skip
