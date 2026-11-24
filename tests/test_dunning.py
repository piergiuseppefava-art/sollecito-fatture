"""Motore di escalation: configurazione, regole, blocchi, promesse, calendario, simulazione."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import ConfigError, load_tenant_config, sync_tenant
from app.config.loader import _dunning
from app.dunning import manual
from app.dunning.engine import DunningError, run_day
from app.importers import cli
from app.models import (
    Allocation,
    BankTransaction,
    Contact,
    DunningAction,
    DunningActionItem,
    DunningCase,
    Event,
    Installment,
    ReconciliationResult,
)
from app.models.enums import (
    ActionStatus,
    AllocationMethod,
    AllocationStatus,
    CaseOutcome,
    CaseStatus,
    PromiseStatus,
)
from app.receivables.aging import installment_lines
from synthetic.evaluate_dunning import evaluate

D = Decimal
# Fattura di prova: rata da 1.000 € con scadenza giovedì 30/4/2026 (scadenza utile uguale).
# Primo sollecito a +10 giorni: domenica 10/5, quindi il primo giorno d'invio è lunedì 11/5.
FIRST_DAY = date(2026, 5, 11)


# --- configurazione ----------------------------------------------------------------------


def test_periodo_di_pausa_a_cavallo_d_anno():
    dc = load_tenant_config("lorvani").dunning
    assert dc.in_quiet_period(date(2026, 12, 23))
    assert dc.in_quiet_period(date(2027, 1, 3))
    assert dc.in_quiet_period(date(2027, 1, 6))
    assert not dc.in_quiet_period(date(2027, 1, 7))
    assert not dc.in_quiet_period(date(2026, 12, 22))
    assert dc.in_quiet_period(date(2026, 8, 15))
    assert not dc.in_quiet_period(date(2026, 8, 26))


@pytest.mark.parametrize(
    "raw, match",
    [
        ({"escalation": [{"level": "a", "days_after_previous": 5, "channel": "email",
                          "template": "t"}]}, "primo livello"),
        ({"escalation": [{"level": "a", "days_from_due": 5, "channel": "email"}]}, "template"),
        ({"escalation": [{"level": "a", "days_from_due": 5, "action": "create_task"}]},
         "assign_to"),
        ({"escalation": [{"level": "a", "days_from_due": 5, "channel": "fax", "template": "t"}]},
         "channel"),
        ({"escalation": [{"level": "preavviso", "days_from_due": 5, "channel": "email",
                          "template": "t"}]}, "riservato"),
        ({"send_days": ["lun"]}, "send_days"),
        ({"quiet_periods": ["8 agosto"]}, "MM-GG"),
        ({"partial_payment": "boh"}, "partial_payment"),
        ({"min_installment_residual_eur": "0"}, "maggiore di zero"),
    ],
)  # fmt: skip
def test_configurazione_non_valida(raw, match):
    with pytest.raises(ConfigError, match=match):
        _dunning(raw)


# --- preparazione ------------------------------------------------------------------------


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def auto_cfg(cfg):
    """Come lorvani, ma i solleciti non richiedono approvazione."""
    levels = tuple(replace(lv, requires_approval=False) for lv in cfg.dunning.escalation)
    return replace(cfg, dunning=replace(cfg.dunning, escalation=levels))


@pytest.fixture
def tenant(session: Session, cfg, make):
    t = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, t)
    return t


@pytest.fixture
def customer(session, make, tenant):
    c = make.customer(tenant, erp_code="C9001", pec="cliente@pec.example")
    session.add(Contact(tenant_id=tenant.id, customer_id=c.id, email="amm@cliente.example",
                        is_primary=True))  # fmt: skip
    session.flush()
    return c


@pytest.fixture
def invoice(make, customer):
    return make.invoice(customer, "1000.00")


def pay(make, tenant, installment, amount, booked):
    tx = make.payment(tenant, amount, booking_date=booked)
    make.allocation(installment, amount, bank_transaction_id=tx.id,
                    method=AllocationMethod.EXACT)  # fmt: skip
    return tx


def actions(session, tenant, **filters) -> list[DunningAction]:
    q = select(DunningAction).where(DunningAction.tenant_id == tenant.id)
    for k, v in filters.items():
        q = q.where(getattr(DunningAction, k) == v)
    return list(session.scalars(q.order_by(DunningAction.id)))


def open_case(session, tenant) -> DunningCase | None:
    return session.scalar(
        select(DunningCase).where(
            DunningCase.tenant_id == tenant.id, DunningCase.status == CaseStatus.OPEN
        )
    )


def last_decision(session, customer) -> dict:
    ev = session.scalar(
        select(Event)
        .where(Event.customer_id == customer.id, Event.event_type == "dunning_decision")
        .order_by(Event.id.desc())
        .limit(1)
    )
    return ev.payload | {"motivo": ev.reason}


# --- primo sollecito, approvazione, livelli ----------------------------------------------


def test_primo_sollecito_dopo_la_soglia_e_nel_primo_giorno_d_invio(session, cfg, tenant,
                                                                   customer, invoice):  # fmt: skip
    run_day(session, cfg, tenant, date(2026, 5, 8))  # 8 giorni di ritardo
    assert actions(session, tenant) == []
    assert open_case(session, tenant) is None

    run_day(session, cfg, tenant, date(2026, 5, 10))  # domenica: non si invia
    assert actions(session, tenant) == []
    case = open_case(session, tenant)
    assert case.next_action == "sollecito_1" and case.next_action_on == FIRST_DAY
    assert last_decision(session, customer)["esito"] == "giorno_non_invio"

    run_day(session, cfg, tenant, FIRST_DAY)
    (a,) = actions(session, tenant)
    assert (a.level, a.status, a.total, a.channel) == (
        "sollecito_1",
        ActionStatus.PENDING_APPROVAL,
        D("1000.00"),
        "email",
    )
    (item,) = session.scalars(select(DunningActionItem).where(DunningActionItem.action_id == a.id))
    assert item.residual == D("1000.00") and item.days_overdue == 11
    assert case.current_level is None  # diventa sollecito_1 solo con l'approvazione


def test_rieseguire_lo_stesso_giorno_non_crea_doppioni(session, cfg, tenant, customer, invoice):
    run_day(session, cfg, tenant, FIRST_DAY)
    run_day(session, cfg, tenant, FIRST_DAY)
    events = session.scalar(select(func.count()).select_from(Event))
    run_day(session, cfg, tenant, FIRST_DAY)
    assert len(actions(session, tenant)) == 1
    assert session.scalar(select(func.count()).select_from(DunningCase)) == 1
    # Solo l'evento dell'esecuzione: le decisioni uguali non si riscrivono.
    assert session.scalar(select(func.count()).select_from(Event)) == events + 1


def test_non_si_torna_indietro_nel_tempo(session, cfg, tenant, customer, invoice):
    run_day(session, cfg, tenant, FIRST_DAY)
    with pytest.raises(DunningError, match="non si torna indietro"):
        run_day(session, cfg, tenant, date(2026, 5, 10))


def test_secondo_livello_dopo_i_giorni_dall_approvazione(session, cfg, tenant, customer,
                                                          invoice):  # fmt: skip
    run_day(session, cfg, tenant, FIRST_DAY)
    run_day(session, cfg, tenant, date(2026, 5, 12))  # in attesa: niente di nuovo
    (a,) = actions(session, tenant)
    manual.approve(session, tenant, a, "mario", date(2026, 5, 12))
    assert open_case(session, tenant).current_level == "sollecito_1"
    run_day(session, cfg, tenant, date(2026, 5, 26))  # 14 giorni: non ancora
    assert len(actions(session, tenant)) == 1
    run_day(session, cfg, tenant, date(2026, 5, 27))  # 15 giorni dall'approvazione
    second = actions(session, tenant)[-1]
    assert second.level == "sollecito_2" and not second.repeat


def test_un_azione_da_approvare_non_la_approva_il_motore(session, cfg, tenant, customer, invoice):
    run_day(session, cfg, tenant, FIRST_DAY)
    (a,) = actions(session, tenant)
    with pytest.raises(DunningError):
        manual.approve(session, tenant, a, "dunning", FIRST_DAY)


def test_dopo_l_ultimo_livello_non_si_propone_altro(session, auto_cfg, tenant, customer, invoice):
    two_levels = replace(auto_cfg.dunning, escalation=auto_cfg.dunning.escalation[:2])
    cfg = replace(auto_cfg, dunning=two_levels)
    run_day(session, cfg, tenant, FIRST_DAY)
    run_day(session, cfg, tenant, date(2026, 5, 26))
    assert [a.level for a in actions(session, tenant)] == ["sollecito_1", "sollecito_2"]
    run_day(session, cfg, tenant, date(2026, 7, 1))
    assert len(actions(session, tenant)) == 2
    assert last_decision(session, customer)["esito"] == "ultimo_livello"


# --- pagamenti ---------------------------------------------------------------------------


def test_pagamento_totale_chiude_la_pratica_il_giorno_dopo(session, cfg, tenant, make, customer,
                                                           invoice):  # fmt: skip
    run_day(session, cfg, tenant, FIRST_DAY)
    pay(make, tenant, invoice.installments[0], "1000.00", date(2026, 5, 13))
    run_day(session, cfg, tenant, date(2026, 5, 13))  # l'estratto di oggi si vede domani
    assert open_case(session, tenant) is not None
    run_day(session, cfg, tenant, date(2026, 5, 14))
    assert open_case(session, tenant) is None
    case = session.scalar(select(DunningCase))
    assert (case.outcome, case.closed_on) == (CaseOutcome.PAID, date(2026, 5, 14))
    (a,) = actions(session, tenant)
    assert a.status == ActionStatus.SUPERSEDED  # non era ancora approvata


def test_pagamento_parziale_ripete_il_livello_una_volta(session, auto_cfg, tenant, make,
                                                        customer, invoice):  # fmt: skip
    cfg, inst = auto_cfg, invoice.installments[0]
    run_day(session, cfg, tenant, FIRST_DAY)
    pay(make, tenant, inst, "300.00", date(2026, 5, 15))
    run_day(session, cfg, tenant, date(2026, 5, 26))
    repeat = actions(session, tenant)[-1]
    assert (repeat.level, repeat.repeat, repeat.total) == ("sollecito_1", True, D("700.00"))
    pay(make, tenant, inst, "200.00", date(2026, 5, 29))
    run_day(session, cfg, tenant, date(2026, 6, 10))
    third = actions(session, tenant)[-1]
    assert (third.level, third.repeat, third.total) == ("sollecito_2", False, D("500.00"))


def test_pagato_tutto_il_sollecitato_le_rate_nuove_ripartono_da_capo(session, auto_cfg, tenant,
                                                                      make, customer,
                                                                      invoice):  # fmt: skip
    cfg = auto_cfg
    run_day(session, cfg, tenant, FIRST_DAY)
    newer = make.invoice(customer, "800.00")
    newer.installments[0].due_date = date(2026, 5, 15)
    session.flush()
    pay(make, tenant, invoice.installments[0], "1000.00", date(2026, 5, 20))
    run_day(session, cfg, tenant, date(2026, 5, 26))
    cases = session.scalars(select(DunningCase).order_by(DunningCase.id)).all()
    assert [c.outcome for c in cases] == [CaseOutcome.PAID, None]
    last = actions(session, tenant)[-1]
    assert (last.level, last.total) == ("sollecito_1", D("800.00"))


def test_sotto_soglia_e_residui_di_pochi_euro_non_si_sollecitano(session, cfg, tenant, make,
                                                                  customer):  # fmt: skip
    make.invoice(customer, "40.00")  # sotto i 50 € di soglia
    for _ in range(3):  # 3 x 20 € = 60 €, ma ogni rata è sotto i 25 € (spese trattenute)
        inv = make.invoice(customer, "1000.00")
        pay(make, tenant, inv.installments[0], "980.00", date(2026, 5, 4))
    run_day(session, cfg, tenant, FIRST_DAY)
    assert actions(session, tenant) == [] and open_case(session, tenant) is None
    assert last_decision(session, customer)["esito"] == "sotto_soglia"


def test_annullamento_riba_conta_solo_prima_dell_insoluto(session, cfg, tenant, make, customer,
                                                          invoice):  # fmt: skip
    inst = invoice.installments[0]
    credit = make.payment(tenant, "1000.00", booking_date=date(2026, 5, 4))
    returned = make.payment(tenant, "-1000.00", booking_date=date(2026, 5, 20))
    make.allocation(inst, "1000.00", bank_transaction_id=credit.id, method=AllocationMethod.EXACT)
    alloc = session.scalar(select(Allocation).where(Allocation.installment_id == inst.id))
    alloc.status, alloc.cancel_reason = AllocationStatus.CANCELLED, "RiBa insoluta"
    alloc.cancelled_at, alloc.cancelled_by = func.now(), "reconciler"
    session.add(ReconciliationResult(
        tenant_id=tenant.id, bank_transaction_id=credit.id, category="riba_credit",
        outcome="reversed", level=0, rule="riba", decided_by="reconciler",
        related_transaction_id=returned.id))  # fmt: skip
    session.flush()

    def residual(on):
        (line,) = installment_lines(session, cfg, tenant.id, on)
        return line.residual

    assert residual(date(2026, 5, 3)) == D("1000.00")
    assert residual(date(2026, 5, 19)) == D("0.00")  # pagata fino all'insoluto
    assert residual(date(2026, 5, 20)) == D("1000.00")


# --- blocchi, promesse, abbinamenti in attesa --------------------------------------------


def test_blocco_del_cliente_e_revoca(session, cfg, tenant, customer, invoice):
    hold = manual.block(session, tenant, customer, "mario", "contestazione", on=date(2026, 5, 4))
    run_day(session, cfg, tenant, FIRST_DAY)
    assert actions(session, tenant) == []
    assert last_decision(session, customer)["esito"] == "blocco"
    manual.release(session, tenant, hold.id, "mario", on=date(2026, 5, 12))
    run_day(session, cfg, tenant, date(2026, 5, 12))
    assert [a.level for a in actions(session, tenant)] == ["sollecito_1"]


def test_blocco_di_una_fattura_esclude_solo_quella(session, cfg, tenant, make, customer, invoice):
    other = make.invoice(customer, "500.00")
    manual.block(session, tenant, customer, "mario", "materiale difettoso", on=date(2026, 5, 4),
                 reason="dispute", invoice_number=invoice.number)  # fmt: skip
    run_day(session, cfg, tenant, FIRST_DAY)
    (a,) = actions(session, tenant)
    (item,) = session.scalars(select(DunningActionItem).where(DunningActionItem.action_id == a.id))
    assert item.installment_id == other.installments[0].id and a.total == D("500.00")


def test_blocco_su_un_azione_in_attesa_la_supera(session, cfg, tenant, customer, invoice):
    run_day(session, cfg, tenant, FIRST_DAY)
    manual.block(session, tenant, customer, "mario", "accordo", on=date(2026, 5, 12))
    run_day(session, cfg, tenant, date(2026, 5, 12))
    (a,) = actions(session, tenant)
    assert a.status == ActionStatus.SUPERSEDED


def test_promessa_mantenuta_e_non_mantenuta(session, cfg, tenant, make, customer, invoice):
    manual.promise(session, tenant, customer, "mario", date(2026, 5, 18), on=date(2026, 5, 8))
    run_day(session, cfg, tenant, FIRST_DAY)
    run_day(session, cfg, tenant, date(2026, 5, 19))  # data promessa + giorno dell'estratto
    assert actions(session, tenant) == []
    assert last_decision(session, customer)["esito"] == "promessa"
    run_day(session, cfg, tenant, date(2026, 5, 20))
    p = session.scalar(select(manual.Promise))
    assert p.status == PromiseStatus.BROKEN
    assert [a.level for a in actions(session, tenant)] == ["sollecito_1"]


def test_promessa_mantenuta_chiude_senza_solleciti(session, cfg, tenant, make, customer, invoice):
    manual.promise(session, tenant, customer, "mario", date(2026, 5, 18), on=date(2026, 5, 8))
    run_day(session, cfg, tenant, FIRST_DAY)
    pay(make, tenant, invoice.installments[0], "1000.00", date(2026, 5, 15))
    run_day(session, cfg, tenant, date(2026, 5, 20))
    assert session.scalar(select(manual.Promise)).status == PromiseStatus.KEPT
    assert actions(session, tenant) == []


def test_abbinamento_proposto_o_movimento_in_coda_bloccano(session, cfg, tenant, make, customer,
                                                           invoice):  # fmt: skip
    tx = make.payment(tenant, "1000.00", booking_date=date(2026, 5, 6))
    make.allocation(invoice.installments[0], "1000.00", confirmed=False,
                    bank_transaction_id=tx.id, method=AllocationMethod.FUZZY)  # fmt: skip
    run_day(session, cfg, tenant, FIRST_DAY)
    assert actions(session, tenant) == []
    assert last_decision(session, customer)["esito"] == "abbinamento_in_attesa"

    other = make.customer(tenant)
    make.invoice(other, "900.00")
    queued = make.payment(tenant, "450.00", booking_date=date(2026, 5, 6))
    session.add(
        ReconciliationResult(
            tenant_id=tenant.id,
            bank_transaction_id=queued.id,
            category="customer_payment",
            customer_id=other.id,
            outcome="queued",
            level=5,
            rule="coda",
            decided_by="reconciler",
        )
    )
    session.flush()  # fmt: skip
    run_day(session, cfg, tenant, date(2026, 5, 12))
    assert last_decision(session, other)["esito"] == "movimento_in_coda"


def test_azione_scartata_si_ripropone_dopo_i_giorni_configurati(session, cfg, tenant, customer,
                                                                invoice):  # fmt: skip
    run_day(session, cfg, tenant, FIRST_DAY)
    (a,) = actions(session, tenant)
    manual.discard(session, tenant, cfg, a, "mario", "ho telefonato io", FIRST_DAY)
    run_day(session, cfg, tenant, date(2026, 5, 14))
    assert len(actions(session, tenant)) == 1
    run_day(session, cfg, tenant, date(2026, 5, 18))  # 7 giorni dopo
    assert [x.level for x in actions(session, tenant)] == ["sollecito_1", "sollecito_1"]


# --- contatti e calendario ---------------------------------------------------------------


def test_contatto_mancante_richiede_una_persona(session, auto_cfg, tenant, make):
    c = make.customer(tenant)  # nessuna email, nessuna PEC
    make.invoice(c, "1000.00")
    run_day(session, auto_cfg, tenant, FIRST_DAY)
    (a,) = actions(session, tenant)
    assert a.issues == ["manca_email"] and a.status == ActionStatus.PENDING_APPROVAL


def test_pausa_estiva_e_festivi(session, cfg, tenant, make, customer):
    inv = make.invoice(customer, "1000.00")
    inv.installments[0].due_date = date(2026, 7, 30)  # +10 = 9 agosto, in pausa fino al 25
    session.flush()
    run_day(session, cfg, tenant, date(2026, 8, 10))
    assert actions(session, tenant) == []
    assert last_decision(session, customer)["esito"] == "pausa"
    assert open_case(session, tenant).next_action_on == date(2026, 8, 26)
    run_day(session, cfg, tenant, date(2026, 8, 26))
    assert len(actions(session, tenant)) == 1


def test_niente_invii_nei_festivi(session, cfg, tenant, make, customer):
    inv = make.invoice(customer, "1000.00")
    inv.installments[0].due_date = date(2026, 5, 22)  # +10 = lunedì 1 giugno
    session.flush()
    run_day(session, cfg, tenant, date(2026, 6, 2))  # Festa della Repubblica
    assert actions(session, tenant) == []
    run_day(session, cfg, tenant, date(2026, 6, 3))
    assert len(actions(session, tenant)) == 1


# --- preavvisi ---------------------------------------------------------------------------


def test_preavviso_solo_per_i_bonifici_e_una_volta(session, cfg, tenant, make, customer):
    bonifico = make.invoice(customer, "700.00")
    riba = make.invoice(customer, "900.00")
    for inv, method in ((bonifico, "MP05"), (riba, "MP12")):
        inv.installments[0].due_date = date(2026, 5, 29)
        inv.installments[0].payment_method = method
    session.flush()
    run_day(session, cfg, tenant, date(2026, 5, 21))  # 8 giorni prima: troppo presto
    assert actions(session, tenant) == []
    run_day(session, cfg, tenant, date(2026, 5, 25))
    (a,) = actions(session, tenant)
    assert (a.kind, a.level, a.status, a.total) == (
        "reminder",
        "preavviso",
        ActionStatus.APPROVED,
        D("700.00"),
    )
    (item,) = session.scalars(select(DunningActionItem).where(DunningActionItem.action_id == a.id))
    assert item.days_overdue == -4
    run_day(session, cfg, tenant, date(2026, 5, 26))
    assert len(actions(session, tenant)) == 1


def test_niente_preavviso_a_chi_ha_una_pratica_aperta(session, cfg, tenant, make, customer,
                                                      invoice):  # fmt: skip
    later = make.invoice(customer, "700.00")
    later.installments[0].due_date = date(2026, 5, 14)
    later.installments[0].payment_method = "MP05"
    session.flush()
    run_day(session, cfg, tenant, FIRST_DAY)
    assert [a.level for a in actions(session, tenant)] == ["sollecito_1"]


# --- simulazione sul dataset ridotto -----------------------------------------------------


def test_simulazione_sul_dataset_ridotto(session, cfg, tenant, small_dataset):
    cli.import_dataset(session, cfg, tenant, small_dataset)
    session.execute(text("ANALYZE"))
    ev = evaluate(session, cfg, tenant, small_dataset, date(2025, 11, 1), date(2026, 4, 30))
    assert ev.unjustified == []
    assert ev.calendar_errors == []
    assert ev.sequence_errors == []
    assert ev.punctual_without_cases == []
    assert sum(v for k, v in ev.actions.items() if k != "preavviso") > 0
    # Ogni azione ha le sue rate, tranne il ringraziamento (le prende dall'ultimo sollecito).
    assert session.scalar(
        select(func.count()).select_from(DunningAction).where(
            DunningAction.kind != "notice",
            ~DunningAction.id.in_(select(DunningActionItem.action_id)),
        )
    ) == 0  # fmt: skip
    assert session.scalar(select(func.count()).select_from(Installment)) > 0
    assert session.scalar(select(func.count()).select_from(BankTransaction)) > 0


def test_il_venerdi_non_si_inviano_solleciti(session, auto_cfg, tenant, make, customer):
    inv = make.invoice(customer, "1000.00")
    inv.installments[0].due_date = date(2026, 5, 5)  # +10 = venerdì 15 maggio
    session.flush()
    run_day(session, auto_cfg, tenant, date(2026, 5, 15))
    assert actions(session, tenant) == []
    assert last_decision(session, customer)["esito"] == "giorno_non_invio"
    run_day(session, auto_cfg, tenant, date(2026, 5, 18))
    assert [a.level for a in actions(session, tenant)] == ["sollecito_1"]


def test_la_telefonata_si_fa_anche_di_venerdi(session, auto_cfg, tenant, customer, invoice):
    run_day(session, auto_cfg, tenant, FIRST_DAY)  # lunedì 11/5
    run_day(session, auto_cfg, tenant, date(2026, 5, 26))  # martedì: secondo sollecito
    run_day(session, auto_cfg, tenant, date(2026, 6, 5))  # venerdì: telefonata
    task = actions(session, tenant)[-1]
    assert (task.level, task.kind, task.planned_on) == ("telefonata", "task", date(2026, 6, 5))
