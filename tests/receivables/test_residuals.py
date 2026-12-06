"""Residuo delle rate: importo meno allocazioni confermate (criterio della Fase 1)."""

from datetime import UTC, datetime
from decimal import Decimal

from app.models import Installment
from app.models.enums import AllocationMethod, AllocationStatus
from app.receivables.balances import installment_balances, invoice_residual
from scripts.esempio_residui import populate


def test_demo_fase1_pagamento_parziale(session):
    ids = populate(session)
    rows = installment_balances(session, ids.tenant_id, invoice_id=ids.invoice_id)

    assert [(r.seq, r.residual, r.status) for r in rows] == [
        (1, Decimal("210.00"), "partial"),
        (2, Decimal("610.00"), "open"),
    ]
    assert invoice_residual(session, ids.tenant_id, ids.invoice_id) == Decimal("820.00")


def test_pagamento_cumulativo_salda_rate(session, make):
    tenant = make.tenant()
    customer = make.customer(tenant)
    invoice = make.invoice(customer, "500.00", "500.00")
    tx = make.payment(tenant, "1000.00")
    for inst in invoice.installments:
        make.allocation(inst, "500.00", bank_transaction_id=tx.id)

    rows = installment_balances(session, tenant.id, invoice_id=invoice.id)
    assert {r.status for r in rows} == {"paid"}
    assert invoice_residual(session, tenant.id, invoice.id) == Decimal("0.00")


def test_proposta_non_riduce_il_residuo_ma_segnala_attesa(session, make):
    tenant = make.tenant()
    customer = make.customer(tenant)
    invoice = make.invoice(customer, "300.00")
    tx = make.payment(tenant, "300.00")
    make.allocation(invoice.installments[0], "300.00", confirmed=False, bank_transaction_id=tx.id)

    (row,) = installment_balances(session, tenant.id, invoice_id=invoice.id)
    assert row.residual == Decimal("300.00")
    assert row.has_pending_match is True
    assert row.pending_amount == Decimal("300.00")


def test_riba_insoluta_riapre_la_rata(session, make):
    tenant = make.tenant()
    customer = make.customer(tenant)
    invoice = make.invoice(customer, "750.00")
    riba = make.payment(tenant, "750.00", description="INCASSO RIBA")
    alloc = make.allocation(invoice.installments[0], "750.00", bank_transaction_id=riba.id)
    assert invoice_residual(session, tenant.id, invoice.id) == Decimal("0.00")

    make.payment(tenant, "-750.00", description="INSOLUTO RIBA")
    alloc.status = AllocationStatus.CANCELLED
    alloc.cancelled_at = datetime.now(UTC)
    alloc.cancelled_by = "test"
    alloc.cancel_reason = "RiBa insoluta"
    session.flush()

    (row,) = installment_balances(session, tenant.id, invoice_id=invoice.id)
    assert row.residual == Decimal("750.00")
    assert row.status == "open"


def test_nota_di_credito_riduce_il_residuo(session, make):
    tenant = make.tenant()
    customer = make.customer(tenant)
    invoice = make.invoice(customer, "1000.00")
    nc = make.credit_note(customer, "150.00", related_invoice_id=invoice.id)
    make.allocation(
        invoice.installments[0],
        "150.00",
        credit_note_id=nc.id,
        method=AllocationMethod.CREDIT_NOTE,
    )

    assert invoice_residual(session, tenant.id, invoice.id) == Decimal("850.00")


def test_residui_isolati_per_tenant(session, make):
    a, b = make.tenant(), make.tenant()
    invoice_a = make.invoice(make.customer(a), "100.00")

    assert installment_balances(session, b.id) == []
    assert invoice_residual(session, b.id, invoice_a.id) == Decimal("0")


def test_importi_decimal_senza_arrotondamenti(session, make):
    tenant = make.tenant()
    invoice = make.invoice(make.customer(tenant), "0.10", "0.20")
    session.expire_all()

    amounts = [session.get(Installment, i.id).amount for i in invoice.installments]
    assert amounts == [Decimal("0.10"), Decimal("0.20")]
    assert all(isinstance(x, Decimal) for x in amounts)
    assert sum(amounts) == Decimal("0.30")
