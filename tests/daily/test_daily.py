"""La giornata (blocco 3): un unico comando idempotente che rispetta giorni d'invio e festivi."""

from dataclasses import replace
from datetime import date

import pytest
from sqlalchemy import func, select

from app import daily
from app.config import load_tenant_config, sync_tenant
from app.models import Contact, DunningAction, Event, Message
from app.models.enums import MessageStatus
from tests.messaging.test_sending import FakeSender

MONDAY = date(2026, 5, 11)  # rata del 30/4 scaduta da 10 giorni


@pytest.fixture
def cfg():
    """Lorvani senza approvazioni: la giornata invia da sola (con l'approvazione servirebbe
    una persona tra un giro e l'altro, provato sotto)."""
    base = load_tenant_config("lorvani")
    levels = tuple(replace(lv, requires_approval=False) for lv in base.dunning.escalation)
    return replace(base, dunning=replace(base.dunning, escalation=levels))


@pytest.fixture
def world(session, make, cfg):
    tenant = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, tenant)
    customer = make.customer(tenant, erp_code="C9001", country="IT",
                             legal_name="Rossi Impianti S.r.l.")  # fmt: skip
    session.add(Contact(tenant_id=tenant.id, customer_id=customer.id, role="administration",
                        email="amm@rossi.example", is_primary=True))  # fmt: skip
    make.invoice(customer, "1234.50", number="77/2026")
    session.flush()
    return tenant


@pytest.fixture
def tools():
    sender = FakeSender()
    offline = daily.Tools(sender=lambda: sender, proposer=lambda cfg: None,
                          classifier=lambda cfg: None, opening=lambda cfg: None)  # fmt: skip
    offline.outbox = sender
    return offline


def counts(session, tenant) -> dict[str, int]:
    def n(model, *where):
        return session.scalar(select(func.count()).select_from(model)
                              .where(model.tenant_id == tenant.id, *where))  # fmt: skip

    return {"azioni": n(DunningAction), "messaggi": n(Message),
            "inviati": n(Message, Message.status == MessageStatus.SENT)}  # fmt: skip


def step(result: daily.TenantDay, name: str) -> daily.StepResult:
    return next(s for s in result.steps if s.name == name)


def test_tutti_i_passi_in_ordine_e_un_sollecito_inviato(session, cfg, world, tools):
    result = daily.run_tenant(session, cfg, MONDAY, tools)
    assert result.ok, result.lines()
    assert [s.name for s in result.steps] == [name for name, _ in daily.STEPS]
    assert step(result, "Invio").counts["inviati"] == 1
    assert len(tools.outbox.sent) == 1
    assert result.sending_stopped is None


def test_rilanciata_la_giornata_non_crea_doppioni(session, cfg, world, tools):
    daily.run_tenant(session, cfg, MONDAY, tools)
    before = counts(session, world)
    again = daily.run_tenant(session, cfg, MONDAY, tools)
    assert again.ok, again.lines()
    assert counts(session, world) == before
    assert step(again, "Invio").counts["inviati"] == 0
    assert len(tools.outbox.sent) == 1


def test_con_l_approvazione_il_giro_dopo_invia_l_azione_approvata(session, world, tools):
    """Alle 8 il motore prepara, una persona approva, alle 15 la giornata invia."""
    from app.dunning import manual

    cfg = load_tenant_config("lorvani")
    first = daily.run_tenant(session, cfg, MONDAY, tools)
    assert step(first, "Invio").counts["inviati"] == 0
    pending = select(DunningAction).where(DunningAction.tenant_id == world.id,
                                          DunningAction.message_id.is_not(None))  # fmt: skip
    for action in session.scalars(pending):
        manual.approve(session, world, action, "giulia@lorvani.example", MONDAY)
    session.commit()
    second = daily.run_tenant(session, cfg, MONDAY, tools)
    assert step(second, "Invio").counts["inviati"] == 1


@pytest.mark.parametrize(
    ("day", "reason"),
    [
        (date(2026, 5, 16), "festivo o fine settimana"),  # sabato
        (date(2026, 6, 2), "festivo o fine settimana"),  # Festa della Repubblica, martedì
    ],
)
def test_nei_giorni_senza_invio_non_parte_nulla(session, cfg, world, tools, day, reason):
    result = daily.run_tenant(session, cfg, day, tools)
    assert result.ok, result.lines()
    assert tools.outbox.sent == []
    assert result.sending_stopped == reason
    assert f"  Invio fermo: {reason}" in result.lines()


def test_giorno_non_d_invio_dalla_configurazione(session, cfg, world, tools):
    cfg = replace(cfg, dunning=replace(cfg.dunning, send_days=frozenset({1, 2, 3})))
    result = daily.run_tenant(session, cfg, MONDAY, tools)  # lunedì escluso
    assert tools.outbox.sent == []
    assert result.sending_stopped == "giorno non d'invio"


def test_estratti_non_aggiornati_il_riepilogo_dice_perche(session, make, cfg, tools):
    tenant = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, tenant, until=date(2026, 4, 20))
    session.flush()
    result = daily.run_tenant(session, cfg, MONDAY, tools)
    assert result.ok, result.lines()
    assert tools.outbox.sent == []
    assert "estratti" in result.sending_stopped
    assert any(line.startswith("  Invio fermo:") and "estratti" in line
               for line in result.lines())  # fmt: skip


def test_un_passo_che_fallisce_ferma_l_azienda_non_le_altre(session, cfg, world, tools):
    def broken(*args):
        raise RuntimeError("server spento")

    steps = [("Scadenzario", daily.step_schedule), ("Rotto", broken),
             ("Invio", daily.step_send)]  # fmt: skip
    result = daily.run_tenant(session, cfg, MONDAY, tools, steps)
    assert not result.ok
    assert [s.name for s in result.steps] == ["Scadenzario", "Rotto"]
    assert "ERRORE: RuntimeError: server spento" in "\n".join(result.lines())
    assert tools.outbox.sent == []


def test_azienda_assente_o_configurazione_rotta(monkeypatch, tools):
    days = daily.run(["non-esiste"], MONDAY, tools, session_factory=lambda: None)
    assert not days[0].ok and "configurazione" in days[0].error


def test_il_riepilogo_non_contiene_indirizzi(session, cfg, world, tools):
    result = daily.run_tenant(session, cfg, MONDAY, tools)
    text = "\n".join(result.lines())
    assert "@" not in text
    assert session.scalar(select(func.count()).select_from(Event)) > 0


def test_comando_codice_d_uscita_e_aziende(monkeypatch, capsys):
    seen = {}

    def fake_run(slugs, day, tools=None):
        seen["slugs"], seen["day"] = slugs, day
        return [daily.TenantDay(s, day, error="prova" if s == "b" else None) for s in slugs]

    monkeypatch.setattr(daily, "run", fake_run)
    monkeypatch.setattr(daily, "tenant_slugs", lambda: ["a", "b"])
    assert daily.main(["--tutte", "--oggi", "2026-05-11"]) == 1
    assert seen == {"slugs": ["a", "b"], "day": MONDAY}
    assert "b · giornata del 11/05/2026: non eseguita (prova)" in capsys.readouterr().out
    assert daily.main(["--tenant", "a"]) == 0


def test_giro_recuperato_la_sera_prepara_ma_non_invia(session, cfg, world, tools, monkeypatch):
    from datetime import datetime, time

    from app import clock
    from app.sending import dispatcher

    late = datetime.combine(MONDAY, time(22, 40), clock.ROME)
    monkeypatch.setattr(dispatcher, "current_time", lambda: late)
    result = daily.run_tenant(session, cfg, MONDAY, tools)
    assert result.ok and tools.outbox.sent == []
    assert step(result, "Testi").counts["testi"] == 1
    assert "  Invio fermo: fuori dalla finestra d'invio (08:00-18:00)" in result.lines()


def test_azienda_configurata_ma_non_importata_si_salta_senza_errore(session, cfg, tools):
    """Un file nuovo in config/tenants prima della prima importazione non deve far partire
    l'avviso all'amministratore a ogni giro: la giornata la salta e lo dice."""
    other = replace(cfg, slug="nuova-azienda")
    (result,) = daily.run([other], MONDAY, tools, session_factory=lambda: session)
    assert result.ok and result.skipped and result.steps == []
    assert result.lines() == ["nuova-azienda · giornata del 11/05/2026: saltata "
                              "(azienda non ancora importata)"]  # fmt: skip
