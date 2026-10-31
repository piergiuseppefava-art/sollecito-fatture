"""Vincoli del database: integrità contabile, isolamento tra aziende, audit."""

from datetime import date
from decimal import Decimal

from sqlalchemy import delete, text, update

from app.models import Allocation, Contact, DunningCase, Event, Installment, Invoice
from app.models.enums import ActorType, AllocationMethod
from tests.conftest import assert_rejected


def test_fattura_duplicata_rifiutata(session, make):
    customer = make.customer(make.tenant())
    first = make.invoice(customer, "100.00")

    assert_rejected(
        session,
        lambda: make.invoice(customer, "100.00", number=first.number),
        match="uq_invoices_tenant_id_document_type_number_issue_date",
    )
    # Stesso numero e data ma tipo diverso (numerazione separata): ammesso.
    make.credit_note(customer, "10.00", number=first.number, issue_date=first.issue_date)


def test_collegamento_tra_aziende_rifiutato(session, make):
    a, b = make.tenant(), make.tenant()
    customer_b = make.customer(b)

    assert_rejected(
        session,
        lambda: make.invoice(customer_b, "100.00", tenant_id=a.id),
        match="fk_invoices_tenant_id_customer_id_customers",
    )
    tx_b = make.payment(b, "100.00")
    invoice_a = make.invoice(make.customer(a), "100.00")
    assert_rejected(
        session,
        lambda: make.allocation(invoice_a.installments[0], "100.00", bank_transaction_id=tx_b.id),
        match="fk_allocations_tenant_id_bank_transaction_id_bank_transactions",
    )


def test_allocazione_richiede_una_sola_origine(session, make):
    tenant = make.tenant()
    customer = make.customer(tenant)
    inst = make.invoice(customer, "100.00").installments[0]
    tx = make.payment(tenant, "100.00")
    nc = make.credit_note(customer, "100.00")

    assert_rejected(session, lambda: make.allocation(inst, "10.00"), match="single_source")
    assert_rejected(
        session,
        lambda: make.allocation(inst, "10.00", bank_transaction_id=tx.id, credit_note_id=nc.id),
        match="single_source",
    )


def test_non_si_alloca_piu_del_dovuto_della_rata(session, make):
    tenant = make.tenant()
    inst = make.invoice(make.customer(tenant), "100.00").installments[0]
    tx1, tx2 = make.payment(tenant, "80.00"), make.payment(tenant, "80.00")
    make.allocation(inst, "80.00", bank_transaction_id=tx1.id)

    assert_rejected(
        session,
        lambda: make.allocation(inst, "30.00", bank_transaction_id=tx2.id),
        match="supera l'importo",
    )
    make.allocation(inst, "20.00", bank_transaction_id=tx2.id)


def test_non_si_alloca_piu_del_disponibile_del_movimento(session, make):
    tenant = make.tenant()
    invoice = make.invoice(make.customer(tenant), "100.00", "100.00")
    tx = make.payment(tenant, "150.00")
    make.allocation(invoice.installments[0], "100.00", bank_transaction_id=tx.id)

    assert_rejected(
        session,
        lambda: make.allocation(invoice.installments[1], "60.00", bank_transaction_id=tx.id),
        match="disponibile",
    )


def test_le_proposte_non_sono_soggette_ai_limiti(session, make):
    # Proposte alternative sullo stesso movimento sono ammesse; il limite vale alla conferma.
    tenant = make.tenant()
    customer = make.customer(tenant)
    tx = make.payment(tenant, "100.00")
    for _ in range(2):
        inst = make.invoice(customer, "100.00").installments[0]
        make.allocation(inst, "100.00", confirmed=False, bank_transaction_id=tx.id)


def test_addebito_non_allocabile(session, make):
    tenant = make.tenant()
    inst = make.invoice(make.customer(tenant), "100.00").installments[0]
    debit = make.payment(tenant, "-100.00")

    assert_rejected(
        session,
        lambda: make.allocation(inst, "100.00", bank_transaction_id=debit.id),
        match="non è un accredito",
    )


def test_nota_di_credito_solo_dello_stesso_cliente(session, make):
    tenant = make.tenant()
    inst = make.invoice(make.customer(tenant), "100.00").installments[0]
    nc_other = make.credit_note(make.customer(tenant), "50.00")

    assert_rejected(
        session,
        lambda: make.allocation(
            inst, "50.00", credit_note_id=nc_other.id, method=AllocationMethod.CREDIT_NOTE
        ),
        match="altro cliente",
    )


def test_fattura_ordinaria_non_usabile_come_nota_di_credito(session, make):
    tenant = make.tenant()
    customer = make.customer(tenant)
    inst = make.invoice(customer, "100.00").installments[0]
    other = make.invoice(customer, "50.00")

    assert_rejected(
        session,
        lambda: make.allocation(inst, "50.00", credit_note_id=other.id),
        match="non è una nota di credito",
    )


def test_niente_rate_sulle_note_di_credito(session, make):
    customer = make.customer(make.tenant())
    nc = make.credit_note(customer, "50.00")

    def add_installment():
        session.add(
            Installment(tenant_id=nc.tenant_id, invoice_id=nc.id, seq=1, amount=Decimal("50.00"))
        )

    assert_rejected(session, add_installment, match="nota di credito")


def test_allocazione_confermata_si_puo_solo_annullare(session, make):
    tenant = make.tenant()
    inst = make.invoice(make.customer(tenant), "100.00").installments[0]
    tx = make.payment(tenant, "100.00")
    alloc = make.allocation(inst, "100.00", bank_transaction_id=tx.id)

    def run(stmt):
        return lambda: session.execute(stmt)

    where = Allocation.id == alloc.id
    assert_rejected(session, run(update(Allocation).where(where).values(amount=Decimal("1"))))
    assert_rejected(session, run(update(Allocation).where(where).values(status="proposed")))
    assert_rejected(session, run(delete(Allocation).where(where)), match="si annulla")
    # Annullare senza motivo viola il CHECK; con motivo è ammesso.
    cancel = dict(status="cancelled", cancelled_at=text("now()"), cancelled_by="test")
    assert_rejected(session, run(update(Allocation).where(where).values(**cancel)))
    session.execute(update(Allocation).where(where).values(**cancel, cancel_reason="errore"))
    # Una volta annullata non si tocca più.
    assert_rejected(
        session, run(update(Allocation).where(where).values(cancel_reason="altro")), "annullata"
    )


def test_proposta_si_puo_cancellare(session, make):
    tenant = make.tenant()
    inst = make.invoice(make.customer(tenant), "100.00").installments[0]
    tx = make.payment(tenant, "100.00")
    alloc = make.allocation(inst, "100.00", confirmed=False, bank_transaction_id=tx.id)

    session.execute(delete(Allocation).where(Allocation.id == alloc.id))


def test_registro_eventi_in_sola_aggiunta(session, make):
    tenant = make.tenant()
    event = Event(tenant_id=tenant.id, actor_type=ActorType.SYSTEM, actor="test", event_type="x")
    session.add(event)
    session.flush()

    where = Event.id == event.id
    assert_rejected(
        session, lambda: session.execute(update(Event).where(where).values(reason="modificato"))
    )
    assert_rejected(session, lambda: session.execute(delete(Event).where(where)))
    assert_rejected(session, lambda: session.execute(text("TRUNCATE events")))


def test_una_sola_pratica_aperta_per_cliente(session, make):
    customer = make.customer(make.tenant())

    def open_case():
        session.add(DunningCase(tenant_id=customer.tenant_id, customer_id=customer.id))

    open_case()
    session.flush()
    assert_rejected(session, open_case, match="uq_dunning_cases_open_per_customer")


def test_vincoli_di_formato(session, make):
    tenant = make.tenant()
    customer = make.customer(tenant)

    assert_rejected(
        session,
        lambda: session.add(Contact(tenant_id=tenant.id, customer_id=customer.id, email="no")),
        match="email_format",
    )
    assert_rejected(
        session,
        lambda: session.add(
            Invoice(
                tenant_id=tenant.id,
                customer_id=customer.id,
                document_type="FT01",
                number="1",
                issue_date=date(2026, 1, 1),
                total_amount=Decimal("1"),
            )
        ),
        match="document_type_format",
    )
    assert_rejected(session, lambda: make.invoice(customer, "-5.00"), match="amount_positive")
    assert_rejected(
        session,
        lambda: make.customer(tenant, vat_country=None, vat_number=None),
        match="has_identifier|vat_country_with_number",
    )
