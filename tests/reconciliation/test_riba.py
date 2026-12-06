"""Ri.Ba. sollecitate solo dopo l'esito della banca (lacuna e, scenario T-12 della specifica).

Una Ri.Ba. la incassa la banca alla scadenza: finché la banca non comunica l'insoluto
(addebito nell'estratto conto) non si sa se è stata pagata, quindi non si sollecita. Una
Ri.Ba. che resta troppo a lungo senza esito si segnala nella pagina Giornata.
"""

from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import func, select

from app.config import load_tenant_config, sync_tenant
from app.dunning.engine import run_day
from app.models import Contact, DunningAction, Event, ReconciliationResult
from app.models.enums import AllocationStatus

D = date(2026, 5, 11)  # lunedì: scadenza 30/4 + 10 giorni


@pytest.fixture
def cfg():
    base = load_tenant_config("lorvani")
    levels = tuple(replace(lv, requires_approval=False) for lv in base.dunning.escalation)
    return replace(base, dunning=replace(base.dunning, escalation=levels))


@pytest.fixture
def tenant(session, cfg, make):
    t = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, t)
    return t


@pytest.fixture
def customer(session, make, tenant):
    c = make.customer(tenant, erp_code="C9001", country="IT", legal_name="Rossi S.r.l.")
    session.add(Contact(tenant_id=tenant.id, customer_id=c.id, role="administration",
                        email="amm@rossi.example", is_primary=True))  # fmt: skip
    session.flush()
    return c


def invoice(make, customer, method: str):
    inv = make.invoice(customer, "1234.50")
    inv.installments[0].payment_method = method
    return inv


def riba_returned(session, make, tenant, cfg, installment, returned_on: date):
    """Accredito della Ri.Ba. alla scadenza, poi insoluto: l'allocazione è annullata."""
    padano = cfg.account("padano").iban
    credit = make.payment(tenant, "1234.50", account_iban=padano, booking_date=date(2026, 4, 30))
    back = make.payment(tenant, "-1234.50", account_iban=padano, booking_date=returned_on)
    alloc = make.allocation(installment, "1234.50", bank_transaction_id=credit.id)
    alloc.status = AllocationStatus.CANCELLED
    alloc.cancelled_at, alloc.cancelled_by = datetime.now(UTC), "test"
    alloc.cancel_reason = f"RiBa insoluta: addebito del {returned_on}"
    session.add_all([
        ReconciliationResult(tenant_id=tenant.id, bank_transaction_id=credit.id,
                             category="riba_credit", customer_id=installment.invoice.customer_id,
                             outcome="reversed", level=1, rule="riba", decided_by="test",
                             related_transaction_id=back.id),
        ReconciliationResult(tenant_id=tenant.id, bank_transaction_id=back.id,
                             category="riba_return", outcome="linked", level=0,
                             rule="riba_insoluta", decided_by="test",
                             related_transaction_id=credit.id),
    ])  # fmt: skip
    session.flush()


def actions(session) -> int:
    return session.scalar(select(func.count(DunningAction.id)))


def test_t12_riba_senza_esito_non_si_sollecita(session, cfg, tenant, customer, make):
    invoice(make, customer, "MP12")
    run_day(session, cfg, tenant, D)
    assert actions(session) == 0
    decision = session.scalars(
        select(Event).where(Event.event_type == "dunning_decision").order_by(Event.id.desc())
    ).first()
    assert decision.payload["esito"] == "riba_in_attesa"


def test_riba_insoluta_si_sollecita(session, cfg, tenant, customer, make):
    inv = invoice(make, customer, "MP12")
    riba_returned(session, make, tenant, cfg, inv.installments[0], date(2026, 5, 6))
    run_day(session, cfg, tenant, D)
    assert actions(session) == 1


def test_insoluto_non_ancora_visibile_non_si_sollecita(session, cfg, tenant, customer, make):
    """L'addebito di oggi si vede domani: oggi la Ri.Ba. risulta ancora pagata."""
    inv = invoice(make, customer, "MP12")
    riba_returned(session, make, tenant, cfg, inv.installments[0], D)
    run_day(session, cfg, tenant, D)
    assert actions(session) == 0


def test_bonifico_scaduto_si_sollecita_come_prima(session, cfg, tenant, customer, make):
    invoice(make, customer, "MP05")
    run_day(session, cfg, tenant, D)
    assert actions(session) == 1


def test_riba_in_attesa_con_altre_fatture_scadute(session, cfg, tenant, customer, make):
    """La Ri.Ba. senza esito resta fuori; il bonifico scaduto dello stesso cliente no."""
    invoice(make, customer, "MP12")
    transfer = invoice(make, customer, "MP05")
    run_day(session, cfg, tenant, D)
    (action,) = session.scalars(select(DunningAction)).all()
    assert action.total == transfer.total_amount


def test_riba_senza_esito_troppo_a_lungo_segnalata(session, cfg, tenant, customer, make):
    from app.reconciliation.bank_data import riba_awaiting_outcome

    inv = invoice(make, customer, "MP12")
    assert cfg.dunning.riba_outcome_days == 10
    assert riba_awaiting_outcome(session, cfg, tenant, date(2026, 5, 8)) == []  # 8 giorni
    (line,) = riba_awaiting_outcome(session, cfg, tenant, D)
    assert line.installment_id == inv.installments[0].id
