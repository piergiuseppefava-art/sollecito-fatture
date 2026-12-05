"""Ricerca globale dell'intestazione: clienti (nome, P.IVA, codice) e fatture (numero).

Solo nell'azienda di chi cerca. I caratteri speciali di LIKE (% e _) valgono come testo.
"""

from dataclasses import dataclass

from sqlalchemy import or_, select

from app.models import Customer, Invoice
from web.context import Ctx

LIMIT = 6


@dataclass
class Hit:
    kind: str  # cliente · fattura
    title: str
    detail: str
    href: str


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search(c: Ctx, query: str) -> list[Hit]:
    q = query.strip()
    if len(q) < 2:
        return []
    pattern = _like(q)
    tid = c.tenant.id
    hits: list[Hit] = []
    customers = c.db.scalars(
        select(Customer)
        .where(Customer.tenant_id == tid,
               or_(Customer.legal_name.ilike(pattern, escape="\\"),
                   Customer.vat_number.ilike(pattern, escape="\\"),
                   Customer.erp_code.ilike(pattern, escape="\\")))
        .order_by(Customer.legal_name).limit(LIMIT)
    ).all()  # fmt: skip
    for cu in customers:
        vat = f"P.IVA {cu.vat_country}{cu.vat_number}" if cu.vat_number else (cu.erp_code or "")
        where = f" · {cu.city}" if cu.city else ""
        hits.append(Hit("cliente", cu.legal_name, f"{vat}{where}", f"/clienti/{cu.id}"))
    invoices = c.db.execute(
        select(Invoice, Customer.legal_name)
        .join(Customer, (Customer.tenant_id == Invoice.tenant_id)
              & (Customer.id == Invoice.customer_id))
        .where(Invoice.tenant_id == tid, Invoice.number.ilike(pattern, escape="\\"))
        .order_by(Invoice.issue_date.desc()).limit(LIMIT)
    ).all()  # fmt: skip
    for inv, name in invoices:
        hits.append(Hit("fattura", f"Fattura {inv.number}",
                        f"{name} · {inv.issue_date:%d/%m/%Y}", f"/fatture/{inv.id}"))  # fmt: skip
    return hits
