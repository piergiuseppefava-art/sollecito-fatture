"""Verifica della Fase 1: un cliente, una fattura con due rate, un pagamento parziale.

Uso:
    uv run python -m scripts.esempio_residui            # inserisce, mostra, poi annulla
    uv run python -m scripts.esempio_residui --commit   # lascia i dati nel database
"""

import argparse
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from app.db import get_session
from app.models import (
    Allocation,
    BankTransaction,
    Contact,
    Customer,
    Event,
    Installment,
    Invoice,
    Tenant,
)
from app.models.enums import (
    ActorType,
    AllocationMethod,
    AllocationStatus,
    ContactRole,
    DueDateSource,
)
from app.receivables.balances import installment_balances, invoice_residual


@dataclass
class DemoIds:
    tenant_id: int
    customer_id: int
    invoice_id: int


def populate(session: Session) -> DemoIds:
    tenant = Tenant(
        slug="demo-fase1", legal_name="Carpenteria Demo S.r.l.", vat_number="01234567890"
    )
    session.add(tenant)
    session.flush()
    t = tenant.id

    customer = Customer(
        tenant_id=t,
        legal_name="Rossi Meccanica S.r.l.",
        vat_country="IT",
        vat_number="09876543210",
        erp_code="C0001",
    )
    session.add(customer)
    session.flush()
    session.add(
        Contact(
            tenant_id=t,
            customer_id=customer.id,
            name="Ufficio amministrazione",
            email="amministrazione@rossi-meccanica.example",
            role=ContactRole.ADMINISTRATION,
            is_primary=True,
        )
    )

    invoice = Invoice(
        tenant_id=t,
        customer_id=customer.id,
        document_type="TD01",
        number="1/2026",
        issue_date=date(2026, 3, 15),
        total_amount=Decimal("1220.00"),
    )
    invoice.installments = [
        Installment(
            tenant_id=t,
            seq=seq,
            due_date=due,
            due_date_source=DueDateSource.XML,
            amount=Decimal("610.00"),
            payment_method="MP05",
        )
        for seq, due in ((1, date(2026, 4, 30)), (2, date(2026, 5, 31)))
    ]
    session.add(invoice)

    payment = BankTransaction(
        tenant_id=t,
        account_iban="IT60X0542811101000000123456",
        booking_date=date(2026, 5, 4),
        amount=Decimal("400.00"),
        description="BONIFICO ACCONTO FT 1/2026",
        payer_name="ROSSI MECCANICA SRL",
        dedup_key="demo-fase1-0001",
    )
    session.add(payment)
    session.flush()

    session.add(
        Allocation(
            tenant_id=t,
            installment_id=invoice.installments[0].id,
            bank_transaction_id=payment.id,
            amount=Decimal("400.00"),
            status=AllocationStatus.CONFIRMED,
            method=AllocationMethod.MANUAL,
            confirmed_at=datetime.now(UTC),
            confirmed_by="demo",
        )
    )
    session.add(
        Event(
            tenant_id=t,
            actor_type=ActorType.USER,
            actor="demo",
            event_type="allocation.confirmed",
            entity_type="bank_transaction",
            entity_id=payment.id,
            customer_id=customer.id,
            reason="Inserimento manuale per la verifica della Fase 1",
        )
    )
    session.flush()
    return DemoIds(tenant_id=t, customer_id=customer.id, invoice_id=invoice.id)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", action="store_true", help="salva i dati invece di annullarli")
    args = parser.parse_args()

    with get_session() as session:
        ids = populate(session)
        print("Rata  Scadenza    Importo   Allocato  Residuo  Stato")
        for row in installment_balances(session, ids.tenant_id, invoice_id=ids.invoice_id):
            print(
                f"{row.seq:>4}  {row.due_date}  {row.amount:>8}  {row.allocated:>8}"
                f"  {row.residual:>7}  {row.status}"
            )
        print(f"Residuo fattura: {invoice_residual(session, ids.tenant_id, ids.invoice_id)}")

        if args.commit:
            session.commit()
            print("Dati salvati (tenant 'demo-fase1').")
        else:
            session.rollback()
            print("Dati annullati (usa --commit per salvarli).")


if __name__ == "__main__":
    main()
