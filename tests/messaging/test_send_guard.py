"""Limite di volume e interruttore degli invii (lacuna c, scenario T-17 della specifica).

Un import sbagliato (fatture doppie, date sbagliate) produce un batch enorme: se i messaggi
del giorno superano il triplo della media degli ultimi 30 giorni, il dispatcher si ferma e
chiede la conferma di una persona. L'interruttore sospende ogni invio dell'azienda (dalla
dashboard o da comando) o di tutte le aziende (`SOLLECITO_INVII_SOSPESI` in .env).
"""

from datetime import timedelta

from sqlalchemy import select

from app.dunning.engine import run_day
from app.messaging.cli import generate
from app.models import Contact, Event
from tests.messaging import test_sending as base
from tests.messaging.test_sending import FIRST_DAY, FakeSender

cfg, tenant = base.cfg, base.tenant


def debtors(session, make, tenant, n: int) -> None:
    for i in range(n):
        c = make.customer(tenant, erp_code=f"C8{i:03d}", country="IT")
        session.add(Contact(tenant_id=tenant.id, customer_id=c.id, role="administration",
                            email=f"amm{i}@cliente.example", is_primary=True))  # fmt: skip
        make.invoice(c, "1000.00")
    session.flush()


def history(session, tenant, per_day: int) -> None:
    """Messaggi inviati nei 30 giorni prima di FIRST_DAY, `per_day` per giorno d'invio."""
    d = FIRST_DAY - timedelta(days=30)
    while d < FIRST_DAY:
        if d.weekday() < 4:  # lunedì-giovedì, come i giorni d'invio di Lorvani
            for _ in range(per_day):
                session.add(Event(tenant_id=tenant.id, actor_type="system", actor="outbox",
                                  event_type="message_sent",
                                  payload={"data": d.isoformat()}))  # fmt: skip
        d += timedelta(days=1)
    session.flush()


def day_of(session, cfg, tenant):
    run_day(session, cfg, tenant, FIRST_DAY)
    generate(session, cfg, tenant)


def dispatch(session, cfg, tenant, **kw):
    from app.sending.dispatcher import Outbox

    sender = FakeSender()
    return Outbox(session, cfg, tenant, sender).dispatch(FIRST_DAY, **kw), sender


# --- T-17: volume anomalo ----------------------------------------------------------------


def test_t17_volume_oltre_il_triplo_si_ferma(session, make, cfg, tenant):
    history(session, tenant, 1)  # circa un messaggio al giorno
    debtors(session, make, tenant, 12)
    day_of(session, cfg, tenant)
    result, sender = dispatch(session, cfg, tenant)
    assert sender.sent == []
    assert "volume" in result.not_allowed
    assert session.scalar(select(Event).where(Event.event_type == "dispatch_volume_blocked"))


def test_t17_confermato_da_una_persona_parte(session, make, cfg, tenant):
    history(session, tenant, 1)
    debtors(session, make, tenant, 12)
    day_of(session, cfg, tenant)
    dispatch(session, cfg, tenant)
    result, sender = dispatch(session, cfg, tenant, confirmed_by="Giulia")
    assert len(sender.sent) == 12
    event = session.scalar(select(Event).where(Event.event_type == "dispatch_volume_confirmed"))
    assert event.actor == "Giulia"


def test_volume_nella_media_parte(session, make, cfg, tenant):
    history(session, tenant, 10)  # dieci al giorno: dodici oggi è normale
    debtors(session, make, tenant, 12)
    day_of(session, cfg, tenant)
    result, sender = dispatch(session, cfg, tenant)
    assert len(sender.sent) == 12


def test_pochi_messaggi_partono_anche_senza_storia(session, make, cfg, tenant):
    """Sotto la soglia minima (10) il controllo non scatta: una nuova azienda non resta
    ferma per tre solleciti."""
    debtors(session, make, tenant, 3)
    day_of(session, cfg, tenant)
    result, sender = dispatch(session, cfg, tenant)
    assert len(sender.sent) == 3


# --- interruttore ------------------------------------------------------------------------


def test_interruttore_dell_azienda(session, make, cfg, tenant):
    from app.sending.dispatcher import pause_sending, resume_sending, sending_paused

    debtors(session, make, tenant, 2)
    day_of(session, cfg, tenant)
    pause_sending(session, tenant, "Giulia", "verifica dei dati", on=FIRST_DAY)
    assert sending_paused(session, tenant)
    result, sender = dispatch(session, cfg, tenant)
    assert sender.sent == [] and "sospesi" in result.not_allowed
    resume_sending(session, tenant, "Giulia", on=FIRST_DAY)
    assert sending_paused(session, tenant) is None
    result, sender = dispatch(session, cfg, tenant)
    assert len(sender.sent) == 2


def test_interruttore_generale(session, make, cfg, tenant, monkeypatch):
    debtors(session, make, tenant, 2)
    day_of(session, cfg, tenant)
    monkeypatch.setenv("SOLLECITO_INVII_SOSPESI", "1")
    result, sender = dispatch(session, cfg, tenant)
    assert sender.sent == [] and "tutte le aziende" in result.not_allowed
    monkeypatch.delenv("SOLLECITO_INVII_SOSPESI")
    result, sender = dispatch(session, cfg, tenant)
    assert len(sender.sent) == 2


def test_soglie_del_volume_in_configurazione(cfg):
    guard = cfg.messaging.volume_guard
    assert (guard.factor, guard.window_days, guard.min_messages) == (3, 30, 10)
