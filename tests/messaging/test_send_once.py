"""Nessun messaggio doppio (lacuna b, scenario T-02 della specifica, RNF-02).

Il motore rilanciato non crea azioni in più; un messaggio non parte due volte nemmeno se il
processo si interrompe tra la consegna al server di posta e il salvataggio. Prima di
consegnare, il messaggio è segnato «in invio» (salvato); se al giro dopo è ancora così, non
si rimanda: una persona verifica se è partito. Nel database, una sola azione di sollecito
valida per pratica, livello e giorno.
"""

import pytest
from sqlalchemy import func, select

from app.dunning.engine import run_day
from app.messaging.cli import generate
from app.models import DunningAction, Message
from app.models.enums import ActionKind, ActionStatus, MessageStatus
from app.sending.dispatcher import Outbox
from app.sending.transport import SendResult
from tests.conftest import assert_rejected
from tests.messaging import test_sending as base
from tests.messaging.test_sending import FIRST_DAY, FakeSender

# Fixture di test_sending: configurazione, azienda, cliente con referente, fattura 77/2026.
cfg, tenant, customer, invoice = base.cfg, base.tenant, base.customer, base.invoice


class CrashAfterDelivery(FakeSender):
    """Consegna l'email e poi il processo si interrompe (prima di salvare)."""

    def send(self, email) -> SendResult:
        super().send(email)
        raise RuntimeError("processo interrotto")


def prepared(session, cfg, tenant):
    run_day(session, cfg, tenant, FIRST_DAY)
    generate(session, cfg, tenant)
    action = session.scalars(
        select(DunningAction).where(DunningAction.kind == ActionKind.MESSAGE)
    ).one()
    session.commit()  # i dati del giorno sono salvati prima dell'invio
    return action, session.get(Message, action.message_id)


def crash(session, cfg, tenant, sender):
    with pytest.raises(RuntimeError):
        Outbox(session, cfg, tenant, sender).dispatch(FIRST_DAY)
    session.rollback()  # il processo è caduto: quello che non era salvato si perde


def test_t02_motore_rilanciato_nessuna_azione_in_piu(session, cfg, tenant, customer, invoice):
    run_day(session, cfg, tenant, FIRST_DAY)
    run_day(session, cfg, tenant, FIRST_DAY)
    assert session.scalar(select(func.count(DunningAction.id))) == 1


def test_t02_invio_rilanciato_un_solo_messaggio(session, cfg, tenant, customer, invoice):
    prepared(session, cfg, tenant)
    sender = FakeSender()
    Outbox(session, cfg, tenant, sender).dispatch(FIRST_DAY)
    Outbox(session, cfg, tenant, sender).dispatch(FIRST_DAY)
    assert len(sender.sent) == 1


def test_processo_interrotto_dopo_la_consegna_non_rimanda(session, cfg, tenant, customer,
                                                         invoice):  # fmt: skip
    action, msg = prepared(session, cfg, tenant)
    crashed = CrashAfterDelivery()
    crash(session, cfg, tenant, crashed)
    again = FakeSender()
    result = Outbox(session, cfg, tenant, again).dispatch(FIRST_DAY)
    assert len(crashed.sent) + len(again.sent) == 1
    session.refresh(msg)
    assert msg.status == MessageStatus.SENDING
    assert [m.id for m in result.unverified] == [msg.id]


def test_invio_da_verificare_partito(session, cfg, tenant, customer, invoice):
    from app.sending.dispatcher import resolve_sending

    action, msg = prepared(session, cfg, tenant)
    crash(session, cfg, tenant, CrashAfterDelivery())
    resolve_sending(session, tenant, msg.id, "Giulia", sent=True, on=FIRST_DAY)
    session.refresh(msg)
    session.refresh(action)
    assert msg.status == MessageStatus.SENT and action.status == ActionStatus.DONE


def test_invio_da_verificare_non_partito_si_rimanda(session, cfg, tenant, customer, invoice):
    from app.sending.dispatcher import resolve_sending

    action, msg = prepared(session, cfg, tenant)
    crash(session, cfg, tenant, CrashAfterDelivery())
    resolve_sending(session, tenant, msg.id, "Giulia", sent=False, on=FIRST_DAY)
    sender = FakeSender()
    Outbox(session, cfg, tenant, sender).dispatch(FIRST_DAY)
    assert len(sender.sent) == 1


def test_server_non_raggiungibile_il_messaggio_resta_da_inviare(session, cfg, tenant, customer,
                                                               invoice):  # fmt: skip
    """Errore di connessione: non è stato consegnato nulla, il messaggio torna in bozza."""
    action, msg = prepared(session, cfg, tenant)
    result = Outbox(session, cfg, tenant, FakeSender(fail=True)).dispatch(FIRST_DAY)
    assert result.error
    assert msg.status == MessageStatus.DRAFT and action.status == ActionStatus.APPROVED
    sender = FakeSender()
    Outbox(session, cfg, tenant, sender).dispatch(FIRST_DAY)
    assert len(sender.sent) == 1


def test_chiave_di_idempotenza_pratica_livello_giorno(session, cfg, tenant, customer, invoice):
    action, _ = prepared(session, cfg, tenant)
    copy = DunningAction(
        tenant_id=tenant.id, customer_id=action.customer_id,
        dunning_case_id=action.dunning_case_id, kind=action.kind, level=action.level,
        channel=action.channel, template=action.template, planned_on=action.planned_on,
        status=ActionStatus.APPROVED, requires_approval=False, total=action.total,
        decided_by="test", decided_on=action.planned_on,
    )  # fmt: skip
    assert_rejected(session, lambda: (session.add(copy), session.flush()), match="uq_dunning")
    assert session.scalar(select(func.count(DunningAction.id))) == 1
