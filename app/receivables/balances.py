"""Residui delle rate, calcolati dalla vista v_installment_balance (mai salvati a mano).

Ogni funzione richiede il tenant: non esistono letture "di tutte le aziende".
"""

from decimal import Decimal

from sqlalchemy import Row, func, select
from sqlalchemy.orm import Session

from app.models.views import installment_balance as ib


def installment_balances(
    session: Session,
    tenant_id: int,
    *,
    invoice_id: int | None = None,
    customer_id: int | None = None,
) -> list[Row]:
    query = select(ib).where(ib.c.tenant_id == tenant_id)
    if invoice_id is not None:
        query = query.where(ib.c.invoice_id == invoice_id)
    if customer_id is not None:
        query = query.where(ib.c.customer_id == customer_id)
    return list(session.execute(query.order_by(ib.c.due_date, ib.c.invoice_id, ib.c.seq)))


def invoice_residual(session: Session, tenant_id: int, invoice_id: int) -> Decimal:
    query = select(func.coalesce(func.sum(ib.c.residual), 0)).where(
        ib.c.tenant_id == tenant_id, ib.c.invoice_id == invoice_id
    )
    return Decimal(session.scalar(query) or 0)  # coalesce: mai None
