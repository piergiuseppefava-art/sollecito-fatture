"""Anomalie dei file importati (dalla pagina Streamlit): quelle registrate all'importazione,
da segnare come risolte, e i controlli sui dati di oggi, che spariscono da soli."""

from dataclasses import dataclass

from sqlalchemy import func, select

from app.importers.report import build_report
from app.models import Customer, ImportIssue, SourceFile
from web.context import Ctx

SEVERITY = {"error": ("Errore", "crit"), "warning": ("Da controllare", "warn")}


def code_label(code: str) -> str:
    """«scadenza_non_plausibile» → «Scadenza non plausibile»."""
    return code.replace("_", " ").capitalize()


@dataclass
class IssueRow:
    issue: ImportIssue
    customer_name: str | None
    filename: str | None

    @property
    def document(self) -> str:
        return str(self.issue.details.get("documento", ""))


def open_count(c: Ctx) -> int:
    return c.db.scalar(select(func.count(ImportIssue.id)).where(
        ImportIssue.tenant_id == c.tenant.id, ImportIssue.resolved_at.is_(None))) or 0  # fmt: skip


def page_context(c: Ctx) -> dict:
    t = c.tenant.id
    rows = [IssueRow(i, name, filename) for i, name, filename in c.db.execute(
        select(ImportIssue, Customer.legal_name, SourceFile.filename)
        .outerjoin(Customer, (Customer.tenant_id == t) & (Customer.id == ImportIssue.customer_id))
        .outerjoin(SourceFile, (SourceFile.tenant_id == t)
                   & (SourceFile.id == ImportIssue.source_file_id))
        .where(ImportIssue.tenant_id == t, ImportIssue.resolved_at.is_(None))
        .order_by(ImportIssue.severity, ImportIssue.code, ImportIssue.id))]  # fmt: skip
    stored = {r.issue.code for r in rows}
    live = [x for x in build_report(c.db, c.cfg, c.tenant) if x.code not in stored]
    return {"issues": rows, "live": live, "severity": SEVERITY, "code_label": code_label,
            "live_documents": any(x.document for x in live)}  # fmt: skip
