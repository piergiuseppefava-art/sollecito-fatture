"""Estratti conto aggiornati prima di sollecitare (lacuna a, scenario T-04 della specifica).

Senza l'estratto conto di ieri il sistema non sa chi ha pagato: il motore non lavora e il
dispatcher non invia nulla. Un movimento importato ma non ancora elaborato dalla
riconciliazione blocca allo stesso modo; uno elaborato e rimasto in coda sospende solo il
cliente a cui potrebbe appartenere.
"""

import itertools
from dataclasses import replace
from datetime import date

import pytest
from sqlalchemy import func, select

from app.config import load_tenant_config, sync_tenant
from app.dunning.engine import run_day
from app.importers.cli import import_bank
from app.messaging.cli import generate
from app.models import (
    Contact,
    DunningAction,
    Event,
    Installment,
    Message,
    ReconciliationResult,
)
from app.models.enums import ActionKind, ActionStatus, MessageStatus
from app.reconciliation.engine import reconcile
from app.sending.dispatcher import Outbox
from tests.messaging.test_sending import FakeSender

D = date(2026, 5, 11)  # lunedì: rata del 30/4 + 10 giorni; serve l'estratto di venerdì 8/5
HEADER = (
    "Data contabile;Data valuta;Dare;Avere;Divisa;Descrizione operazione;Causale;"
    "Ordinante/Beneficiario;IBAN controparte;Riferimento banca\n"
)
_n = itertools.count(1)


@pytest.fixture
def cfg():
    base = load_tenant_config("lorvani")
    levels = tuple(replace(lv, requires_approval=False) for lv in base.dunning.escalation)
    return replace(base, dunning=replace(base.dunning, escalation=levels))


@pytest.fixture
def tenant(session, cfg):
    return sync_tenant(session, cfg)


def debtor(session, make, tenant, code: str):
    c = make.customer(tenant, erp_code=code, country="IT", legal_name=f"Cliente {code} S.r.l.")
    session.add(Contact(tenant_id=tenant.id, customer_id=c.id, role="administration",
                        email=f"amm@{code.lower()}.example", is_primary=True))  # fmt: skip
    session.flush()
    make.invoice(c, "1234.50")
    return c


@pytest.fixture
def customer(session, make, tenant):
    return debtor(session, make, tenant, "C9001")


def statement(session, cfg, tenant, tmp_path, key, booked, *, name=None, until=None,
              reconciled=True):  # fmt: skip
    """Importa un estratto CSV del conto `key` con una commissione per ogni data in `booked`."""
    n = next(_n)
    name = name or f"estratto_conto_{key}_{max(booked).isoformat()}.csv"
    rows = "".join(
        f"{d:%d/%m/%Y};{d:%d/%m/%Y};1,50;;EUR;COMMISSIONI;Spese {n}-{i};;;R{n}{i}\n"
        for i, d in enumerate(booked)
    )
    path = tmp_path / str(n) / name
    path.parent.mkdir()
    path.write_text(HEADER + rows, encoding="utf-8")
    kw = {"until": until} if until is not None else {}
    result = import_bank(session, cfg, tenant, path, **kw)
    if reconciled:
        reconcile(session, cfg, tenant)
    return result


def both(session, cfg, tenant, tmp_path, day):
    for key in ("orobica", "padano"):
        statement(session, cfg, tenant, tmp_path, key, [day])


def actions(session):
    return session.scalar(select(func.count(DunningAction.id)))


def approved_message(session, cfg, tenant, day=D):
    run_day(session, cfg, tenant, day)
    generate(session, cfg, tenant)
    action = session.scalars(
        select(DunningAction).where(DunningAction.kind == ActionKind.MESSAGE)
    ).one()
    assert action.status == ActionStatus.APPROVED
    return action, session.get(Message, action.message_id)


# --- T-04: estratto mancante -------------------------------------------------------------


def test_t04_estratto_fermo_il_motore_non_propone(session, cfg, tenant, customer, tmp_path):
    both(session, cfg, tenant, tmp_path, date(2026, 5, 5))  # fermo al martedì prima
    result = run_day(session, cfg, tenant, D)
    assert actions(session) == 0
    assert "orobica" in result.blocked and "05/05/2026" in result.blocked
    assert session.scalar(select(Event).where(Event.event_type == "dunning_run_blocked"))


def test_con_l_estratto_di_venerdi_il_lunedi_si_lavora(session, cfg, tenant, customer, tmp_path):
    both(session, cfg, tenant, tmp_path, date(2026, 5, 8))
    result = run_day(session, cfg, tenant, D)
    assert result.blocked is None
    assert actions(session) == 1


def test_t04_estratto_fermo_niente_invii(session, cfg, tenant, customer, tmp_path):
    both(session, cfg, tenant, tmp_path, D)
    action, msg = approved_message(session, cfg, tenant)
    sender = FakeSender()
    result = Outbox(session, cfg, tenant, sender).dispatch(date(2026, 5, 13))  # serve il 12/5
    assert sender.sent == []
    assert "estratt" in result.not_allowed
    assert action.status == ActionStatus.APPROVED and msg.status == MessageStatus.DRAFT
    assert session.scalar(select(Event).where(Event.event_type == "dispatch_blocked"))


def test_t04_si_ferma_anche_il_ringraziamento(session, cfg, tenant, customer, tmp_path):
    """Tutto ciò che parte dal dispatcher si ferma, avvisi compresi."""
    both(session, cfg, tenant, tmp_path, D)
    approved_message(session, cfg, tenant)
    session.execute(
        DunningAction.__table__.update().values(kind=ActionKind.NOTICE, template="ringraziamento")
    )
    sender = FakeSender()
    Outbox(session, cfg, tenant, sender).dispatch(date(2026, 5, 13))
    assert sender.sent == []


def test_un_conto_mai_importato_blocca(session, cfg, tenant, customer, tmp_path):
    statement(session, cfg, tenant, tmp_path, "orobica", [date(2026, 5, 8)])
    result = run_day(session, cfg, tenant, D)
    assert actions(session) == 0
    assert "padano" in result.blocked


def test_conto_non_obbligatorio_non_blocca(session, cfg, tenant, customer, tmp_path):
    accounts = tuple(replace(a, statement_required=a.key != "padano") for a in cfg.bank_accounts)
    cfg = replace(cfg, bank_accounts=accounts)
    statement(session, cfg, tenant, tmp_path, "orobica", [date(2026, 5, 8)])
    result = run_day(session, cfg, tenant, D)
    assert result.blocked is None
    assert actions(session) == 1


# --- movimenti non elaborati o in coda ---------------------------------------------------


def test_movimento_non_ancora_riconciliato_blocca(session, cfg, tenant, customer, tmp_path):
    both(session, cfg, tenant, tmp_path, date(2026, 5, 8))
    statement(session, cfg, tenant, tmp_path, "orobica", [date(2026, 5, 8)], reconciled=False)
    result = run_day(session, cfg, tenant, D)
    assert actions(session) == 0
    assert "non ancora riconciliat" in result.blocked


def test_movimento_in_coda_sospende_solo_il_suo_cliente(session, make, cfg, tenant, customer,
                                                       tmp_path):  # fmt: skip
    from app.reconciliation.bank_data import queued_payments

    other = debtor(session, make, tenant, "C9002")
    both(session, cfg, tenant, tmp_path, date(2026, 5, 8))
    tx = make.payment(tenant, "500.00", account_iban=cfg.account("orobica").iban,
                      booking_date=date(2026, 5, 8))  # fmt: skip
    session.add(ReconciliationResult(tenant_id=tenant.id, bank_transaction_id=tx.id,
                                     category="customer_payment", customer_id=customer.id,
                                     outcome="queued", level=5, rule="test",
                                     reason="importo diverso",
                                     decided_by="reconciliation"))  # fmt: skip
    session.flush()
    result = run_day(session, cfg, tenant, D)
    assert result.blocked is None
    proposed = set(session.scalars(select(DunningAction.customer_id)))
    assert proposed == {other.id}
    assert [(t.id, c.id) for t, c in queued_payments(session, tenant, D)] == [(tx.id, customer.id)]


# --- data "aggiornato al" ----------------------------------------------------------------


def covered(session, key):
    ev = session.scalars(
        select(Event)
        .where(Event.event_type == "bank_statement_covered", Event.payload["conto"].astext == key)
        .order_by(Event.id.desc())
    ).first()
    return ev.payload["fino_al"], ev.payload["origine"]


def test_aggiornato_al_dal_nome_del_file(session, cfg, tenant, tmp_path):
    statement(session, cfg, tenant, tmp_path, "padano", [date(2026, 5, 4)],
              name="estratto_conto_padano_20260508.csv")  # fmt: skip
    assert covered(session, "padano") == ("2026-05-08", "nome del file")


def test_aggiornato_al_dall_ultima_data_contabile(session, cfg, tenant, tmp_path):
    statement(session, cfg, tenant, tmp_path, "padano", [date(2026, 5, 4), date(2026, 5, 6)],
              name="estratto_conto_padano.csv")  # fmt: skip
    assert covered(session, "padano") == ("2026-05-06", "ultima data contabile")


def test_aggiornato_al_indicato_a_mano_e_file_ricaricato(session, cfg, tenant, tmp_path):
    """La correzione vale anche ricaricando lo stesso file (già importato)."""
    statement(session, cfg, tenant, tmp_path, "padano", [date(2026, 5, 4)],
              name="estratto_conto_padano.csv")  # fmt: skip
    path = next(tmp_path.glob("*/estratto_conto_padano.csv"))
    again = import_bank(session, cfg, tenant, path, until=date(2026, 5, 8))
    assert again.status == "già importato"
    assert covered(session, "padano") == ("2026-05-08", "indicata")


# --- azioni approvate rimaste ferme ------------------------------------------------------


def test_azione_ferma_inviata_entro_3_giorni_lavorativi(session, cfg, tenant, make, tmp_path):
    """Approvata giovedì 14/5, ferma lunedì 18/5 (manca l'estratto di venerdì), inviata
    martedì 19/5: 3 giorni lavorativi, anche se di calendario sono 5."""
    debtor(session, make, tenant, "C9001")
    both(session, cfg, tenant, tmp_path, date(2026, 5, 14))
    action, msg = approved_message(session, cfg, tenant, date(2026, 5, 14))
    sender = FakeSender()
    blocked = Outbox(session, cfg, tenant, sender).dispatch(date(2026, 5, 18))
    assert blocked.not_allowed and sender.sent == []
    both(session, cfg, tenant, tmp_path, date(2026, 5, 18))
    result = Outbox(session, cfg, tenant, sender).dispatch(date(2026, 5, 19))
    assert len(sender.sent) == 1, result
    assert action.status == ActionStatus.DONE


def test_azione_ferma_oltre_3_giorni_lavorativi_torna_in_approvazione(
    session, cfg, tenant, customer, tmp_path
):
    both(session, cfg, tenant, tmp_path, D)
    action, msg = approved_message(session, cfg, tenant)  # approvata lunedì 11/5
    sender = FakeSender()
    Outbox(session, cfg, tenant, sender).dispatch(date(2026, 5, 13))  # ferma: manca il 12/5
    both(session, cfg, tenant, tmp_path, date(2026, 5, 15))
    Outbox(session, cfg, tenant, sender).dispatch(date(2026, 5, 18))  # 5 giorni lavorativi
    assert sender.sent == []
    assert action.status == ActionStatus.PENDING_APPROVAL
    assert action.requires_approval and action.decided_by is None
    assert msg.status == MessageStatus.DRAFT


def test_azione_ferma_ricontrolla_il_residuo(session, cfg, tenant, customer, make, tmp_path):
    both(session, cfg, tenant, tmp_path, D)
    action, msg = approved_message(session, cfg, tenant)
    sender = FakeSender()
    Outbox(session, cfg, tenant, sender).dispatch(date(2026, 5, 13))  # ferma: manca il 12/5
    inst = session.scalars(select(Installment)).one()
    tx = make.payment(tenant, "1234.50", account_iban=cfg.account("orobica").iban,
                      booking_date=date(2026, 5, 13))  # fmt: skip
    make.allocation(inst, "1234.50", bank_transaction_id=tx.id)
    both(session, cfg, tenant, tmp_path, date(2026, 5, 13))
    Outbox(session, cfg, tenant, sender).dispatch(date(2026, 5, 14))  # 3 giorni: ricontrollo
    assert sender.sent == []
    assert action.status == ActionStatus.SUPERSEDED


def queued(session, make, cfg, tenant, customer_id):
    """Movimento elaborato dalla riconciliazione e rimasto in coda manuale."""
    tx = make.payment(tenant, "500.00", account_iban=cfg.account("orobica").iban,
                      booking_date=date(2026, 5, 8))  # fmt: skip
    session.add(ReconciliationResult(tenant_id=tenant.id, bank_transaction_id=tx.id,
                                     category="customer_payment", customer_id=customer_id,
                                     outcome="queued", level=5, rule="test",
                                     reason="importo diverso",
                                     decided_by="reconciliation"))  # fmt: skip
    session.flush()
    return tx


def test_movimento_in_coda_senza_cliente_solo_avviso(session, make, cfg, tenant, customer,
                                                    tmp_path):  # fmt: skip
    """Nessun cliente ipotizzato: nessun blocco, nessuna sospensione, ma l'avviso c'è."""
    from app.reconciliation.bank_data import queued_payments

    both(session, cfg, tenant, tmp_path, date(2026, 5, 8))
    tx = queued(session, make, cfg, tenant, None)
    result = run_day(session, cfg, tenant, D)
    assert result.blocked is None and actions(session) == 1
    assert [(t.id, c) for t, c in queued_payments(session, tenant, D)] == [(tx.id, None)]


def test_movimento_in_coda_il_dispatcher_ferma_solo_quel_cliente(session, make, cfg, tenant,
                                                               customer, tmp_path):  # fmt: skip
    other = debtor(session, make, tenant, "C9002")
    both(session, cfg, tenant, tmp_path, D)
    run_day(session, cfg, tenant, D)
    generate(session, cfg, tenant)
    queued(session, make, cfg, tenant, customer.id)  # arriva dopo l'approvazione
    sender = FakeSender()
    result = Outbox(session, cfg, tenant, sender).dispatch(D)
    assert result.not_allowed is None
    assert [e["To"] for e in sender.sent] == ["amm@c9002.example"]
    assert sum(result.superseded.values()) == 1
    assert other.id != customer.id
