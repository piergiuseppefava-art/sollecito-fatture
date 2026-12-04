"""Fase 10: logica della dashboard (oggi, andamento, modifiche, referenti) e pagine."""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

from app import pipeline
from app.config import load_tenant_config, sync_tenant
from app.customer_admin import AdminError, add_contact, add_note, notes, set_active, set_primary
from app.dunning.engine import DunningError, discard, run_day
from app.importers.report import resolve_issue
from app.messaging.cli import generate
from app.messaging.edit import EditError, edit_message
from app.models import (
    BankTransaction,
    Contact,
    DunningAction,
    Event,
    ImportIssue,
    Message,
    Tenant,
)
from app.models.enums import ActionKind, ActionStatus
from app.reconciliation.engine import reconcile
from app.reporting.overview import month_starts, overview
from dashboard import common

D = Decimal
DAY = date(2026, 5, 11)  # rata del 30/4 scaduta da 11 giorni (lunedì)


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg, make):
    t = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, t)
    return t


@pytest.fixture
def customer(session, make, tenant):
    c = make.customer(tenant, erp_code="C9001", country="IT", legal_name="Rossi Impianti S.r.l.")
    session.add(Contact(tenant_id=tenant.id, customer_id=c.id, role="administration",
                        email="amm@rossi.example", is_primary=True))  # fmt: skip
    session.flush()
    return c


@pytest.fixture
def invoice(make, customer):
    return make.invoice(customer, "1000.00", "220.00", number="77/2026")


def pending_action(session, cfg, tenant) -> DunningAction:
    """Il primo sollecito proposto (in attesa di approvazione), con il testo in bozza."""
    run_day(session, cfg, tenant, DAY)
    action = session.scalars(
        select(DunningAction).where(DunningAction.kind == ActionKind.MESSAGE)
    ).one()
    assert action.status == ActionStatus.PENDING_APPROVAL
    generate(session, cfg, tenant)
    return action


# --- panoramica --------------------------------------------------------------------------


def test_panoramica(session, make, cfg, tenant, customer, invoice):
    # Una seconda fattura già saldata: 30 giorni dall'emissione al pagamento, 5 di ritardo.
    paid = make.invoice(customer, "500.00", number="78/2026", issue_date=date(2026, 3, 1))
    paid.installments[0].due_date = date(2026, 3, 26)
    tx = make.payment(tenant, "500.00", booking_date=date(2026, 3, 31))
    make.allocation(paid.installments[0], "500.00", bank_transaction_id=tx.id)
    part = make.payment(tenant, "400.00", booking_date=date(2026, 5, 4))
    make.allocation(invoice.installments[0], "400.00", bank_transaction_id=part.id)
    o = overview(session, cfg, tenant.id, DAY)
    assert o.overdue == D("820.00")  # 600 + 220 scadute il 30/4
    assert o.not_due == 0 and o.customers_overdue == 1
    assert sum(o.buckets.values()) == o.overdue
    assert [b.legal_name for b in o.top] == ["Rossi Impianti S.r.l."]
    # DSO: crediti aperti 820 / fatturato 90 gg (1220 + 500) × 90
    assert o.invoiced_window == D("1720.00")
    assert o.dso == (D("820") / D("1720") * 90).quantize(D("0.1"))
    assert (o.days_to_pay, o.days_late, o.paid_invoices_window) == (D("30.0"), D("5.0"), 1)
    march = next(p for p in o.trend if p.month == date(2026, 3, 1))
    may = next(p for p in o.trend if p.month == date(2026, 5, 1))
    assert (march.invoiced, march.collected) == (D("1720.00"), D("500.00"))
    assert (may.collected, may.overdue_end) == (D("400.00"), D("820.00"))


def test_mesi_della_panoramica():
    assert month_starts(date(2026, 2, 10), 3) == [date(2025, 12, 1), date(2026, 1, 1),
                                                  date(2026, 2, 1)]  # fmt: skip


# --- modifiche e decisioni ---------------------------------------------------------------


def test_modifica_del_testo_ricontrollata(session, cfg, tenant, customer, invoice):
    action = pending_action(session, cfg, tenant)
    msg = session.get(Message, action.message_id)
    original = msg.body_text
    new_body = original.replace("Gentili signori,", "Gentili signori, buongiorno.")
    edit_message(session, cfg, tenant, action, "Sollecito fatture", new_body, "mario")
    assert msg.subject == "Sollecito fatture" and "buongiorno." in msg.body_text
    ev = session.scalars(select(Event).where(Event.event_type == "message_edited")).one()
    assert ev.actor == "mario" and ev.payload["prima"]["testo"] == original

    wrong = new_body.replace("220,00", "200,00")  # un importo diverso da quello calcolato
    with pytest.raises(EditError, match="controllo dei dati"):
        edit_message(session, cfg, tenant, action, "x", wrong, "mario")
    no_iban = "\n".join(line for line in new_body.splitlines() if "IBAN" not in line)
    with pytest.raises(EditError):
        edit_message(session, cfg, tenant, action, "x", no_iban, "mario")
    with pytest.raises(EditError, match="nome"):
        edit_message(session, cfg, tenant, action, "x", new_body, "")
    assert "buongiorno." in msg.body_text  # nulla cambiato dai tentativi falliti


def test_rimanda_di_n_giorni(session, cfg, tenant, customer, invoice):
    action = pending_action(session, cfg, tenant)
    discard(session, tenant, cfg, action, "mario", "ferie del cliente", DAY, retry_days=20)
    assert action.retry_after == date(2026, 5, 31) and action.status == ActionStatus.DISCARDED
    with pytest.raises(DunningError):
        discard(session, tenant, cfg, action, "mario", "x", DAY, retry_days=0)


def test_note_e_referenti(session, tenant, customer):
    with pytest.raises(AdminError):
        add_note(session, tenant, customer, "", "nota")
    add_note(session, tenant, customer, "mario", "Telefonato: paga venerdì")
    assert [e.reason for e in notes(session, tenant, customer)] == ["Telefonato: paga venerdì"]
    new = add_contact(session, tenant, customer, "mario", " Contabilita@Rossi.example ",
                      primary=True)  # fmt: skip
    old = session.scalar(select(Contact).where(Contact.email == "amm@rossi.example"))
    assert new.email == "contabilita@rossi.example" and new.is_primary and not old.is_primary
    set_primary(session, tenant, old, "mario")
    assert old.is_primary and not new.is_primary
    set_active(session, tenant, old, "mario", False)
    assert not old.active and not old.is_primary
    with pytest.raises(AdminError):
        add_contact(session, tenant, customer, "mario", "non-valido")
    kinds = set(session.scalars(select(Event.event_type).where(Event.actor == "mario")))
    assert {"customer_note", "contact_added", "contact_primary", "contact_deactivated"} <= kinds


def test_anomalia_risolta(session, tenant, customer):
    issue = ImportIssue(tenant_id=tenant.id, severity="warning", code="rate_non_quadrano",
                        message="Le rate non quadrano", fingerprint="a" * 64,
                        customer_id=customer.id)  # fmt: skip
    session.add(issue)
    session.flush()
    with pytest.raises(ValueError, match="nota"):
        resolve_issue(session, tenant, issue.id, "mario", " ")
    resolve_issue(session, tenant, issue.id, "mario", "corretto nel gestionale")
    assert issue.resolved_by == "mario" and issue.resolved_at is not None
    with pytest.raises(ValueError, match="già risolta"):
        resolve_issue(session, tenant, issue.id, "mario", "di nuovo")


# --- giornata ----------------------------------------------------------------------------

STATEMENT = (
    "Data contabile;Data valuta;Dare;Avere;Divisa;Descrizione operazione;Causale;"
    "Ordinante/Beneficiario;IBAN controparte;Riferimento banca\n"
    "11/05/2026;11/05/2026;;1.220,00;EUR;BONIFICO SEPA DA;Saldo fattura 77/2026;"
    "ROSSI IMPIANTI SRL;IT02A0306909606100000063171;1260511000001\n"
)


def test_estratto_del_giorno_importato_e_riconciliato(session, cfg, tenant, customer, invoice,
                                                      monkeypatch, tmp_path):  # fmt: skip
    monkeypatch.setattr(pipeline, "UPLOADS", tmp_path)
    no_llm = replace(cfg, reconciliation=replace(cfg.reconciliation,
                     llm=replace(cfg.reconciliation.llm, enabled=False)))  # fmt: skip
    data = STATEMENT.encode()
    result, run = pipeline.import_bank_statement(session, no_llm, tenant,
                                              "estratto_conto_orobica_2026-05-11.csv", data,
                                              None)  # fmt: skip
    assert (result.status, result.counts["movimenti"]) == ("importato", 1)
    assert run.processed == 1
    [saved] = list(tmp_path.rglob("*.csv"))
    assert saved.name == "estratto_conto_orobica_2026-05-11.csv"  # conto riconosciuto dal nome
    again, _ = pipeline.import_bank_statement(
        session, no_llm, tenant, "estratto_conto_orobica_2026-05-11.csv", data, None
    )
    assert again.status == "già importato"  # stesso file: nessun duplicato
    queue = pipeline.reconciliation_queue(session, tenant, until=DAY)
    assert all(i.tx.booking_date <= DAY for i in queue)


# --- pagine ------------------------------------------------------------------------------

PAGES = ["oggi", "andamento", "approvazioni", "riconciliazione", "risposte", "clienti",
         "anomalie", "simulatore", "stima"]  # fmt: skip


def app_for(page: str) -> AppTest:
    return AppTest.from_string(
        f"""
import streamlit as st
from dashboard import common
from dashboard.views import {page}
c = common.sidebar()
st.session_state["_ctx"] = c
{page}.render()
""",
        default_timeout=30,
    )


@pytest.fixture
def ui(session, monkeypatch, tenant):
    monkeypatch.setattr(common, "SESSION_FACTORY", lambda: session)
    monkeypatch.setenv("SOLLECITO_OGGI", DAY.isoformat())
    monkeypatch.setattr(common, "tenant_slugs", lambda: ["lorvani"])
    return session


@pytest.mark.parametrize("page", PAGES)
def test_le_pagine_si_aprono(ui, customer, invoice, page):
    at = app_for(page).run()
    assert not at.exception, at.exception


def test_senza_nome_niente_azioni(ui, cfg, tenant, customer, invoice):
    pending_action(ui, cfg, tenant)
    at = app_for("approvazioni").run()
    approve = next(b for b in at.button if b.label.startswith("✅ Approva"))
    assert approve.disabled


def test_approvazione_dalla_dashboard(ui, cfg, tenant, customer, invoice):
    action = pending_action(ui, cfg, tenant)
    at = app_for("approvazioni")
    at.run()
    at.sidebar.text_input(key="user").set_value("mario").run()
    next(b for b in at.button if b.label.startswith("✅ Approva")).click().run()
    assert not at.exception, at.exception
    assert action.status == ActionStatus.APPROVED and action.decided_by == "mario"
    ev = ui.scalars(select(Event).where(Event.event_type == "dunning_action_approved")).one()
    assert ev.actor == "mario"


def test_nota_dalla_scheda_cliente(ui, tenant, customer, invoice):
    at = app_for("clienti").run()
    at.sidebar.text_input(key="user").set_value("mario").run()
    at.text_area[0].set_value("Richiamare lunedì")  # nel form: vale all'invio
    next(b for b in at.button if b.label == "Aggiungi").click().run()
    assert not at.exception, at.exception
    assert [e.reason for e in notes(ui, tenant, customer)] == ["Richiamare lunedì"]


def test_testo_del_cliente_mai_come_markdown(ui, cfg, tenant, customer, invoice):
    """Una risposta con markdown e un link: nella pagina resta testo, non diventa un link."""
    ui.add(Message(tenant_id=tenant.id, customer_id=customer.id, direction="inbound",
                   status="to_review", from_address="x@rossi.example", subject="Re: sollecito",
                   body_text="**Pagato!** [clicca qui](http://phishing.example)",
                   classification="altro",
                   classification_data={"da_fare": ["leggere"]}))  # fmt: skip
    ui.flush()
    at = app_for("risposte").run()
    assert not at.exception
    assert any("[clicca qui](http://phishing.example)" in c.value for c in at.code)
    assert not any("phishing" in m.value for m in at.markdown)


def test_cose_da_fare_per_menu_e_panoramica(ui, cfg, tenant, customer, invoice):
    ctx = common.Ctx(ui, cfg, tenant, DAY, "mario", False, "test")
    assert common.pending(ctx) == common.Pending(0, 0, 0, 0, 0)  # estratti fino al 2099
    pending_action(ui, cfg, tenant)
    assert common.pending(ctx).approvals == 1
    later = common.Ctx(ui, cfg, tenant, date(2100, 1, 4), "mario", False, "test")
    assert common.pending(later).statements == len(
        [a for a in cfg.bank_accounts if a.statement_required]
    )


def test_tenant_del_db(ui, tenant):
    assert ui.scalar(select(Tenant.slug)) == "lorvani"


def page_with_name(page: str) -> AppTest:
    at = app_for(page)
    at.run()
    at.sidebar.text_input(key="user").set_value("mario").run()
    return at


def html_text(at: AppTest) -> str:
    return " ".join(h.proto.body for h in at.get("html"))


def test_oggi_prepara_i_solleciti(ui, cfg, tenant, customer, invoice):
    """La riga «Prepara i solleciti di oggi»: motore del giorno e testi delle email."""
    at = page_with_name("oggi")
    at.button(key="do-prepare").click().run()
    assert not at.exception, at.exception
    action = ui.scalars(select(DunningAction).where(DunningAction.kind == ActionKind.MESSAGE)
                        ).one()  # fmt: skip
    assert action.message_id is not None  # testo già scritto, pronto da approvare
    assert not any(b.key == "do-texts" for b in at.button)
    assert "Approva un sollecito" in html_text(at)  # la riga dopo, con il collegamento


def test_oggi_le_cose_in_ordine(ui, cfg, tenant, customer, invoice):
    """Prima l'estratto conto; i solleciti aspettano i dati della banca; poi le approvazioni."""
    from dashboard.views.oggi import plan

    late = common.Ctx(ui, cfg, tenant, date(2100, 1, 4), "mario", False, "test")
    tasks = {t.key: t for t in plan(late).todo}
    assert next(iter(tasks)) == "statement"
    assert tasks["prepare"].state == "wait"
    ctx = common.Ctx(ui, cfg, tenant, DAY, "mario", False, "test")
    assert [t.key for t in plan(ctx).todo] == ["prepare"]
    pending_action(ui, cfg, tenant)
    today = plan(ctx)
    keys = [t.key for t in today.todo]
    assert keys == ["approvals"]  # niente avvisi senza approvazione: nessuna email pronta
    assert "Solleciti di oggi preparati" in today.done
    assert today.count == len(keys)


def test_modifica_del_testo_dalla_scheda(ui, cfg, tenant, customer, invoice):
    action = pending_action(ui, cfg, tenant)
    at = page_with_name("approvazioni")
    assert customer.legal_name in html_text(at)  # scheda con l'anteprima dell'email
    body = at.text_area(key=f"body{action.id}")
    body.set_value(body.value + "\n\nVi contatteremo anche per telefono.")
    at.button(key=f"save{action.id}").click().run()
    assert not at.exception, at.exception
    assert "anche per telefono" in ui.get(Message, action.message_id).body_text


def test_riconciliazione_dalla_scheda(ui, cfg, tenant, customer, invoice):
    at = app_for("riconciliazione").run()
    assert "Tutto in ordine." in html_text(at)
    tx = ui.get(BankTransaction, make_unknown_payment(ui, cfg, tenant))
    at = page_with_name("riconciliazione")
    assert "1 movimento da verificare." in html_text(at)
    at.text_input(key=f"why{tx.id}").set_value("vendita rottami")
    at.button(key=f"ignbtn{tx.id}").click().run()
    assert not at.exception, at.exception
    at = app_for("riconciliazione").run()
    assert "Tutto in ordine." in html_text(at)


def make_unknown_payment(session, cfg, tenant) -> int:
    """Un incasso che nessuna regola sa abbinare: finisce nella coda manuale."""
    tx = BankTransaction(tenant_id=tenant.id, account_iban="IT60X0542811101000000123456",
                         booking_date=DAY, amount=D("123.45"), dedup_key="tx-ignoto",
                         payer_name="SCONOSCIUTO SPA", description="pagamento")  # fmt: skip
    session.add(tx)
    session.flush()
    no_llm = replace(cfg, reconciliation=replace(cfg.reconciliation,
                     llm=replace(cfg.reconciliation.llm, enabled=False)))  # fmt: skip
    reconcile(session, no_llm, tenant)
    return tx.id


def test_messaggio_dei_solleciti_preparati():
    from dashboard.views.oggi import prepared

    assert prepared(2, 4, []) == (
        "Pronte: 2 azioni da approvare e 2 avvisi pronti da inviare senza approvazione"
    )
    assert prepared(1, 1, []) == "Pronte: 1 azione da approvare"
    assert prepared(0, 0, ["x"]) == "Nessuna azione nuova per oggi. Testi non generati: x"


def test_risposta_gestita_dalla_scheda(ui, cfg, tenant, customer, invoice):
    msg = Message(tenant_id=tenant.id, customer_id=customer.id, direction="inbound",
                  status="to_review", from_address="x@rossi.example", subject="Re: sollecito",
                  body_text="Pagheremo il 30.", classification="promessa",
                  received_at=datetime(2030, 1, 7, 9, 0, tzinfo=UTC),
                  classification_confidence=D("0.92"),
                  classification_data={"riassunto": "<b>Promette</b> di pagare",
                                       "da_fare": ["confermare la data"]})  # fmt: skip
    ui.add(msg)
    ui.flush()
    at = page_with_name("risposte")
    text = html_text(at)
    assert "1 risposta da leggere." in text and "sicura al 92%" in text
    assert "Ricevuta il" not in text  # ricevuta «dopo» la data di lavoro (demo): niente data
    assert "&lt;b&gt;Promette" in text and "<b>Promette" not in text  # dal modello: solo testo
    at.text_input(key=f"note{msg.id}").set_value("sentito al telefono")
    at.button(key=f"done{msg.id}").click().run()
    assert not at.exception, at.exception
    assert "Nessuna risposta da leggere." in html_text(app_for("risposte").run())


def test_scheda_cliente_e_stima(ui, cfg, tenant, customer, invoice):
    at = app_for("clienti").run()
    assert not at.exception, at.exception
    assert customer.legal_name in html_text(at) and "220,00" in html_text(at)
    at = app_for("stima").run()
    assert not at.exception, at.exception
    assert "Scenario" in html_text(at)


def test_una_scheda_alla_volta(ui, tenant, customer):
    """Anomalie (come approvazioni, incassi, risposte): una scheda, «Salta», «Vedi tutte»."""
    issues = [ImportIssue(tenant_id=tenant.id, severity="warning", code="rate_non_quadrano",
                          message=f"anomalia {n}", fingerprint=str(n) * 64,
                          customer_id=customer.id) for n in (1, 2)]  # fmt: skip
    ui.add_all(issues)
    ui.flush()
    at = page_with_name("anomalie")
    keys = lambda: {t.key for t in at.text_input}  # noqa: E731
    assert f"resnote{issues[0].id}" in keys() and f"resnote{issues[1].id}" not in keys()
    assert "1 di 2" in html_text(at)
    at.button(key="next-anomalie").click().run()
    assert f"resnote{issues[1].id}" in keys() and "2 di 2" in html_text(at)
    at.toggle(key="all-anomalie").set_value(True).run()
    assert {f"resnote{i.id}" for i in issues} <= keys()


def test_anomalia_risolta_dalla_pagina(ui, tenant, customer):
    issue = ImportIssue(tenant_id=tenant.id, severity="warning", code="rate_non_quadrano",
                        message="<i>Le rate</i> non quadrano", fingerprint="b" * 64,
                        customer_id=customer.id)  # fmt: skip
    ui.add(issue)
    ui.flush()
    at = page_with_name("anomalie")
    text = html_text(at)
    assert "1 anomalia da controllare." in text and "Rate non quadrano." in text
    assert "&lt;i&gt;Le rate" in text  # messaggio dal file importato: solo testo
    at.text_input(key=f"resnote{issue.id}").set_value("corretto nel gestionale")
    at.button(key=f"resbtn{issue.id}").click().run()
    assert not at.exception, at.exception
    assert issue.resolved_by == "mario"
    assert "Nessuna anomalia aperta." in html_text(app_for("anomalie").run())
