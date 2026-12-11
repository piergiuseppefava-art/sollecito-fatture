"""Fase 9: azioni sulle risposte classificate (blocchi, promesse, documenti, coda manuale).

Il modello è sostituito da un classificatore finto che restituisce la risposta preparata:
qui si prova cosa fa il codice con quella risposta, non la qualità della classificazione
(quella si misura con synthetic.evaluate_replies).
"""

from dataclasses import replace
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import main as api
from app.dunning.engine import DunningEngine, run_day
from app.messaging.cli import generate
from app.models import Contact, DunningAction, Event, Hold, Message, Promise
from app.models.enums import (
    ActionKind,
    ActionStatus,
    HoldReason,
    MessageStatus,
    PromiseSource,
    PromiseStatus,
)
from app.replies import actions
from app.replies.actions import add_business_days, classify_pending
from app.replies.classifier import ModelAnswer
from app.replies.inbound import ingest_raw
from app.replies.manual import (
    ReplyError,
    close_reply,
    confirm_contact,
    link_reply,
    reject_contact,
    review_queue,
)
from app.sending.dispatcher import Outbox
from tests.messaging import test_sending as base
from tests.messaging.test_sending import FIRST_DAY, FakeSender, reply

# Fixture di test_sending: configurazione, azienda, cliente con referente, fattura 77/2026,
# sollecito inviato.
cfg, tenant, customer, invoice, sent = base.cfg, base.tenant, base.customer, base.invoice, base.sent

DAY = FIRST_DAY  # lunedì 11/5/2026


class FakeClassifier:
    """Restituisce la risposta preparata e registra i testi ricevuti."""

    def __init__(self, **data):
        base = {
            "categoria": "altro",
            "altre_categorie": [],
            "confidenza": 0.95,
            "data_promessa": None,
            "importo_promesso": None,
            "fatture": [],
            "nuovo_contatto": None,
            "documenti_richiesti": [],
            "riassunto": "Risposta del cliente.",
        }
        self.data = None if data.get("fail") else base | data
        self.texts: list[str] = []

    def __call__(self, subject, text) -> ModelAnswer:
        self.texts.append(text)
        if self.data is None:
            return ModelAnswer(None, "non disponibile")
        return ModelAnswer(dict(self.data), model="finto")


def receive(session, cfg, sent, text, **kw) -> Message:
    _, msg = sent
    r = ingest_raw(session, reply(cfg, msg, text, **kw))
    return session.get(Message, r.message_id)


def classify(session, cfg, tenant, clf, on=DAY, sender=None):
    return classify_pending(session, cfg, tenant, clf, on, sender)


def holds(session, customer):
    return session.scalars(
        select(Hold).where(Hold.customer_id == customer.id).order_by(Hold.id)
    ).all()


def test_gia_pagato_sospende_in_attesa_dell_incasso(session, cfg, tenant, customer, sent):
    msg = receive(session, cfg, sent, "Il bonifico è partito venerdì.")
    [r] = classify(session, cfg, tenant, FakeClassifier(categoria="gia_pagato"))
    assert r.status == MessageStatus.CLASSIFIED and msg.status == MessageStatus.CLASSIFIED
    [hold] = holds(session, customer)
    assert hold.reason == HoldReason.PAYMENT_CLAIMED and hold.invoice_id is None
    assert hold.expires_on == add_business_days(cfg, DAY, 5) == date(2026, 5, 18)
    assert hold.created_by == "classificatore"
    assert DunningEngine(session, cfg, tenant, date(2026, 5, 12)).blocker_for(customer.id)
    assert msg.classification == "gia_pagato"
    assert msg.classification_data["azioni"] and not msg.classification_data["da_fare"]

    # Seconda dichiarazione nella finestra: niente sospensione, decide una persona.
    second = receive(session, cfg, sent, "Ve l'ho già detto, abbiamo pagato.")
    [r2] = classify(session, cfg, tenant, FakeClassifier(categoria="gia_pagato"),
                    on=date(2026, 5, 25))  # fmt: skip
    assert r2.status == MessageStatus.TO_REVIEW and "già dichiarato" in r2.todo[0]
    assert len(holds(session, customer)) == 1 and second.status == MessageStatus.TO_REVIEW


def test_promessa_con_data_registrata_con_conferma(session, cfg, tenant, customer, sent):
    msg = receive(session, cfg, sent, "Pagheremo entro fine mese 1.234,50 €.")
    clf = FakeClassifier(categoria="promessa", data_promessa="entro fine mese",
                         importo_promesso="1.234,50 €")  # fmt: skip
    [r] = classify(session, cfg, tenant, clf)
    [promise] = session.scalars(select(Promise)).all()
    assert (promise.promised_date, str(promise.amount)) == (date(2026, 5, 31), "1234.50")
    assert promise.source == PromiseSource.EMAIL and promise.message_id == msg.id
    assert promise.created_by == "classificatore"
    notice = session.scalars(
        select(DunningAction).where(DunningAction.kind == ActionKind.NOTICE)
    ).one()
    assert notice.template == "conferma_promessa"
    assert r.status == MessageStatus.CLASSIFIED and not holds(session, customer)


def test_promessa_vaga_registrata_senza_conferma_e_da_verificare(session, cfg, tenant, sent):
    receive(session, cfg, sent, "Pagheremo a giugno.")
    [r] = classify(session, cfg, tenant,
                   FakeClassifier(categoria="promessa", data_promessa="a giugno"))  # fmt: skip
    [promise] = session.scalars(select(Promise)).all()
    assert promise.promised_date == date(2026, 6, 30)
    assert not session.scalars(
        select(DunningAction).where(DunningAction.kind == ActionKind.NOTICE)
    ).all()  # nessuna conferma al cliente di una data vaga
    assert r.status == MessageStatus.TO_REVIEW and "espressione vaga" in r.todo[0]


@pytest.mark.parametrize(
    "text, fragment, problem",
    [
        ("Pagheremo nei prossimi giorni.", None, "senza data"),
        ("Pagheremo il 30/12/2026.", "30/12/2026", "oltre 60 giorni"),
        ("Pagato con valuta 01/05/2026.", "01/05/2026", "già passata"),
    ],
)
def test_promessa_senza_data_utile_sospende_e_va_in_coda(session, cfg, tenant, customer, sent,
                                                        text, fragment, problem):  # fmt: skip
    receive(session, cfg, sent, text)
    [r] = classify(session, cfg, tenant,
                   FakeClassifier(categoria="promessa", data_promessa=fragment))  # fmt: skip
    assert not session.scalars(select(Promise)).all()
    [hold] = holds(session, customer)
    assert hold.reason == HoldReason.UNDER_REVIEW
    assert hold.expires_on == add_business_days(cfg, DAY, 7)
    assert r.status == MessageStatus.TO_REVIEW and problem in r.todo[0]


def test_dopo_una_promessa_mancata_decide_una_persona(session, make, cfg, tenant, customer,
                                                      sent):  # fmt: skip
    session.add(Promise(tenant_id=tenant.id, customer_id=customer.id,
                        promised_date=date(2026, 4, 30), source=PromiseSource.PHONE,
                        status=PromiseStatus.BROKEN, created_by="mario"))  # fmt: skip
    receive(session, cfg, sent, "Pagheremo entro fine mese.")
    [r] = classify(
        session, cfg, tenant, FakeClassifier(categoria="promessa", data_promessa="entro fine mese")
    )
    assert session.scalar(select(Promise).where(Promise.status == PromiseStatus.OPEN)) is None
    assert "non mantenuta" in r.todo[0] and holds(session, customer)


def test_contestazione_blocca_la_fattura_e_la_inoltra(session, cfg, tenant, customer, invoice,
                                                      sent):  # fmt: skip
    session.add(Contact(tenant_id=tenant.id, customer_id=customer.id, role="sales",
                        email="acquisti@rossi.example"))  # fmt: skip
    receive(session, cfg, sent, "La fattura 77/2026 ha un prezzo sbagliato. Pagheremo dopo.")
    forward = FakeSender()
    clf = FakeClassifier(categoria="promessa", altre_categorie=["contestazione"],
                         data_promessa="dopo", fatture=["77/2026"])  # fmt: skip
    [r] = classify(session, cfg, tenant, clf, sender=forward)
    assert r.category == "contestazione"  # la regola del codice prevale sul modello
    assert not session.scalars(select(Promise)).all()
    [hold] = holds(session, customer)
    assert (hold.reason, hold.invoice_id, hold.expires_on) == (HoldReason.DISPUTE, invoice.id,
                                                                None)  # fmt: skip
    [email] = forward.sent
    assert "acquisti@rossi.example" in email["To"] and "qualita@lorvani.example" in email["To"]
    assert "prezzo sbagliato" in email.get_content()
    assert r.status == MessageStatus.TO_REVIEW and "gestire la contestazione" in r.todo
    # Riepilogo in parole (si legge nella pagina Risposte), con il numero del blocco per `sblocca`.
    done = f"sollecito bloccato sulla fattura 77/2026 (contestazione, blocco {hold.id})"
    assert done in r.actions


def test_contestazione_senza_fattura_riconosciuta_blocca_il_cliente(session, cfg, tenant,
                                                                    customer, sent):  # fmt: skip
    receive(session, cfg, sent, "La merce della 999/2026 era difettosa.")
    [r] = classify(session, cfg, tenant,
                   FakeClassifier(categoria="contestazione", fatture=["999/2026"]))  # fmt: skip
    [hold] = holds(session, customer)
    assert hold.invoice_id is None and hold.reason == HoldReason.DISPUTE
    assert any("non trovate" in t for t in r.todo)
    assert any("inoltrare" in t for t in r.todo)  # nessun server di posta: lo fa una persona


def test_richiesta_documenti_prepara_l_invio_in_approvazione(session, cfg, tenant, customer,
                                                             invoice, sent):  # fmt: skip
    receive(session, cfg, sent, "Mandateci copia della fattura 77/2026.")
    [r] = classify(session, cfg, tenant,
                   FakeClassifier(categoria="richiesta_documenti", fatture=["77"],
                                  documenti_richiesti=["fatture"]))  # fmt: skip
    action = session.scalars(
        select(DunningAction).where(DunningAction.template == "invio_documenti")
    ).one()
    assert action.status == ActionStatus.PENDING_APPROVAL and action.kind == ActionKind.NOTICE
    assert r.status == MessageStatus.CLASSIFIED
    generate(session, cfg, tenant)
    msg = session.get(Message, action.message_id)
    assert msg.to_addresses == ["amm@rossi.example"]  # dall'anagrafica, non dal mittente
    assert [a["fattura"] for a in msg.attachments] == ["77/2026"]


def test_documenti_da_mittente_sconosciuto_sempre_in_approvazione(session, cfg, tenant, sent):
    auto = replace(cfg, replies=replace(cfg.replies, documents_requires_approval=False))
    receive(session, auto, sent, "Mandateci l'estratto conto.", da="ignoto@altro.example")
    classify(session, auto, tenant,
             FakeClassifier(categoria="richiesta_documenti",
                            documenti_richiesti=["estratto_conto"]))  # fmt: skip
    action = session.scalars(
        select(DunningAction).where(DunningAction.template == "invio_documenti")
    ).one()
    assert action.status == ActionStatus.PENDING_APPROVAL
    assert action.decision_note == "mittente non tra i referenti del cliente"


def test_ddt_e_documenti_secondari(session, cfg, tenant, customer, sent):
    receive(session, cfg, sent, "Pagata la 77/2026; mandateci il DDT firmato.")
    [r] = classify(
        session, cfg, tenant, FakeClassifier(categoria="gia_pagato", documenti_richiesti=["ddt"])
    )
    assert holds(session, customer)[0].reason == HoldReason.PAYMENT_CLAIMED
    assert not session.scalars(
        select(DunningAction).where(DunningAction.template == "invio_documenti")
    ).all()
    assert r.todo == ["procurare e inviare: ddt"] and r.status == MessageStatus.TO_REVIEW


def test_dilazione_sospende_mentre_si_decide(session, cfg, tenant, customer, sent):
    receive(session, cfg, sent, "Possiamo pagare in tre rate?")
    [r] = classify(session, cfg, tenant, FakeClassifier(categoria="dilazione"))
    [hold] = holds(session, customer)
    assert hold.reason == HoldReason.UNDER_REVIEW
    assert hold.expires_on == add_business_days(cfg, DAY, 5)
    assert r.todo == ["decidere sulla richiesta di dilazione"]


def test_dilazione_inoltrata_a_chi_decide(session, cfg, tenant, sent):
    """Con `routing.extensions` la richiesta arriva anche a chi deve decidere."""
    cfg = replace(
        cfg, replies=replace(cfg.replies, forward_extensions_to=("direzione@lorvani.example",))
    )
    receive(session, cfg, sent, "Possiamo pagare in tre rate?")
    forward = FakeSender()
    [r] = classify(session, cfg, tenant, FakeClassifier(categoria="dilazione"), sender=forward)
    assert "dilazione inoltrata a direzione@lorvani.example" in r.actions
    [email] = forward.sent
    assert email["To"] == "direzione@lorvani.example"
    assert email["Subject"].startswith("[Dilazione]")
    assert "Possiamo pagare in tre rate?" in email.get_content()


def test_contatto_sbagliato_proposto_e_confermato(session, cfg, tenant, customer, sent):
    msg = receive(session, cfg, sent, "Scrivete a contabilita@rossi.example",
                  da="amm@rossi.example")  # fmt: skip
    clf = FakeClassifier(categoria="contatto_errato", confidenza=0.95,
                         nuovo_contatto="contabilita@rossi.example")  # fmt: skip
    [r] = classify(session, cfg, tenant, clf)
    assert "confermare il nuovo contatto contabilita@rossi.example" in r.todo
    assert not session.scalar(select(Contact).where(Contact.email == "contabilita@rossi.example"))
    with pytest.raises(ReplyError):
        confirm_contact(session, tenant, msg.id, "classificatore")  # serve una persona
    new = confirm_contact(session, tenant, msg.id, "mario")
    old = session.scalar(select(Contact).where(Contact.email == "amm@rossi.example"))
    assert new.is_primary and new.active and not old.active and not old.is_primary
    assert msg.status == MessageStatus.REVIEWED


def test_contatto_rifiutato(session, cfg, tenant, sent):
    msg = receive(session, cfg, sent, "Scrivete a x@rossi.example")
    classify(
        session,
        cfg,
        tenant,
        FakeClassifier(categoria="contatto_errato", nuovo_contatto="x@rossi.example"),
    )
    reject_contact(session, tenant, msg.id, "mario")
    assert msg.status == MessageStatus.REVIEWED
    assert not session.scalar(select(Contact).where(Contact.email == "x@rossi.example"))


def test_incerta_va_in_coda_con_una_sola_sospensione(session, cfg, tenant, customer, sent):
    receive(session, cfg, sent, "Ok.")
    [r] = classify(session, cfg, tenant, FakeClassifier(categoria="altro"))
    assert r.status == MessageStatus.TO_REVIEW and len(holds(session, customer)) == 1
    receive(session, cfg, sent, "Ok, ok.")
    receive(
        session,
        cfg,
        sent,
        "Pagheremo.",
    )
    results = classify(session, cfg, tenant,
                       FakeClassifier(categoria="promessa", confidenza=0.5))  # fmt: skip
    assert [x.status for x in results] == [MessageStatus.TO_REVIEW] * 2
    assert len(holds(session, customer)) == 1  # una sola sospensione nella finestra
    assert not session.scalars(select(Promise)).all()  # incerta: nessuna azione
    assert len(review_queue(session, tenant)) == 3


def test_modello_non_disponibile_va_in_coda(session, cfg, tenant, sent):
    receive(session, cfg, sent, "Abbiamo pagato.")
    [r] = classify(session, cfg, tenant, FakeClassifier(fail=True))
    assert r.category is None and r.status == MessageStatus.TO_REVIEW


def test_risposta_automatica_nessuna_azione(session, cfg, tenant, customer, sent):
    receive(session, cfg, sent, "Sono fuori ufficio fino al 20.")
    [r] = classify(session, cfg, tenant, FakeClassifier(categoria="risposta_automatica"))
    assert r.status == MessageStatus.CLASSIFIED and not holds(session, customer)


def test_mittente_sconosciuto_si_collega_a_mano(session, cfg, tenant, customer, sent):
    msg = receive(session, cfg, sent, "Abbiamo pagato.", da="chi@boh.example", no_refs=True)
    assert msg.customer_id is None
    clf = FakeClassifier(categoria="gia_pagato")
    [r] = classify(session, cfg, tenant, clf)
    assert r.status == MessageStatus.TO_REVIEW and clf.texts == []  # il modello non è chiamato
    with pytest.raises(ReplyError):
        close_reply(session, tenant, msg.id, "")
    link_reply(session, tenant, msg.id, customer, "mario")
    [r] = classify(session, cfg, tenant, clf)
    assert r.category == "gia_pagato" and holds(session, customer)


def test_al_modello_solo_il_testo_del_cliente(session, cfg, tenant, sent):
    receive(session, cfg, sent, "Pagheremo venerdì.\nTel. 035 4421100\n--\nMario Rossi")
    clf = FakeClassifier(categoria="altro")
    classify(session, cfg, tenant, clf)
    [text] = clf.texts
    assert "Pagheremo venerdì." in text
    assert "4421100" not in text and "Mario Rossi" not in text


def test_eventi_e_motore(session, cfg, tenant, customer, sent):
    receive(session, cfg, sent, "Contestiamo tutto.")
    classify(session, cfg, tenant, FakeClassifier(categoria="contestazione"))
    ev = session.scalars(select(Event).where(Event.event_type == "reply_classified")).one()
    assert ev.actor == "classificatore" and ev.payload["stato"] == MessageStatus.TO_REVIEW
    # Il giorno dopo il motore non sollecita il cliente bloccato.
    run_day(session, cfg, tenant, date(2026, 5, 26))
    assert DunningEngine(session, cfg, tenant, date(2026, 5, 26)).blocker_for(customer.id)


def test_avviso_documenti_parte_anche_con_blocco(session, cfg, tenant, customer, invoice, sent):
    """Un avviso richiesto dal cliente non si ferma per il blocco del sollecito."""
    auto = replace(cfg, replies=replace(cfg.replies, documents_requires_approval=False))
    receive(session, auto, sent, "Abbiamo pagato; mandateci copia della 77/2026.")
    classify(session, auto, tenant,
             FakeClassifier(categoria="gia_pagato", fatture=["77/2026"],
                            documenti_richiesti=["fatture"]))  # fmt: skip
    generate(session, auto, tenant)
    result = Outbox(session, auto, tenant, FakeSender()).dispatch(date(2026, 5, 12))
    assert result.sent["invio_documenti"] == 1


def test_webhook_classifica_in_sottofondo(session, monkeypatch, cfg, tenant, sent):
    calls = []
    api.app.dependency_overrides[api.db] = lambda: session
    api.app.dependency_overrides[api.forwarder] = lambda: None
    api.app.dependency_overrides[api.background_classifier] = lambda: calls.append
    try:
        _, msg = sent
        client = TestClient(api.app)
        answer = client.post("/webhooks/inbound", json={
            "from": "amm@rossi.example", "to": [msg.reply_to], "subject": "Re: x",
            "text": "Abbiamo pagato."})  # fmt: skip
        assert answer.status_code == 200 and calls == [None]
    finally:
        api.app.dependency_overrides.clear()
    assert actions.ACTOR == "classificatore"


def test_documenti_non_toccano_il_sollecito_in_attesa(session, cfg, tenant, customer, invoice):
    """Il motore ammette una sola azione in attesa per pratica e supera quella che non
    torna: l'avviso con i documenti sta fuori dalla pratica e resta valido."""
    pending = replace(cfg, dunning=replace(cfg.dunning, escalation=tuple(
        replace(lv, requires_approval=True) for lv in cfg.dunning.escalation)))  # fmt: skip
    run_day(session, pending, tenant, DAY)
    sollecito = session.scalars(
        select(DunningAction).where(DunningAction.kind == ActionKind.MESSAGE)
    ).one()
    assert sollecito.status == ActionStatus.PENDING_APPROVAL
    generate(session, pending, tenant)
    Outbox(session, pending, tenant, FakeSender()).dispatch(DAY)
    msg = session.get(Message, sollecito.message_id)
    msg.status = MessageStatus.SENT  # come se fosse partito
    receive(session, pending, (sollecito, msg), "Mandateci copia della 77/2026.")
    classify(session, pending, tenant,
             FakeClassifier(categoria="richiesta_documenti", fatture=["77/2026"],
                            documenti_richiesti=["fatture"]))  # fmt: skip
    docs = session.scalars(
        select(DunningAction).where(DunningAction.template == "invio_documenti")
    ).one()
    assert docs.dunning_case_id is None and docs.status == ActionStatus.PENDING_APPROVAL
    run_day(session, pending, tenant, date(2026, 5, 12))
    assert docs.status == ActionStatus.PENDING_APPROVAL  # il motore non l'ha superata


@pytest.mark.parametrize(
    "documents, expected",
    [(["fatture"], ["77/2026"]), (["estratto_conto"], ["77/2026", "88/2026"])],
)
def test_documenti_senza_numero_di_fattura(session, make, cfg, tenant, customer, invoice, sent,
                                           documents, expected):  # fmt: skip
    """Senza numeri citati: le fatture scadute; con l'estratto conto anche quelle a scadere,
    che in tabella non hanno ritardo."""
    future = make.invoice(customer, "500.00", number="88/2026")
    future.installments[0].due_date = date(2026, 6, 30)
    session.flush()
    receive(session, cfg, sent, "Mandateci i documenti.")
    classify(
        session,
        cfg,
        tenant,
        FakeClassifier(categoria="richiesta_documenti", documenti_richiesti=documents),
    )
    generate(session, cfg, tenant)
    action = session.scalars(
        select(DunningAction).where(DunningAction.template == "invio_documenti")
    ).one()
    msg = session.get(Message, action.message_id)
    assert [a["fattura"] for a in msg.attachments] == expected
    if "88/2026" in expected:
        row = next(line for line in msg.body_text.splitlines() if line.startswith("88/2026"))
        assert row.rstrip().endswith("—")


def test_classificazione_dopo_il_webhook_nel_giorno_di_lavoro(monkeypatch):
    """Nella demo (SOLLECITO_OGGI) le risposte arrivate col webhook si leggono in quel giorno:
    una promessa «venerdì 18 settembre» non deve risultare nel passato."""
    from app.api import main as api_main

    seen = []

    class FakeSession:
        def commit(self): ...
        def rollback(self): ...
        def close(self): ...

    monkeypatch.setenv("SOLLECITO_OGGI", "2026-09-07")
    monkeypatch.setattr(api_main, "get_session", FakeSession)
    monkeypatch.setattr(api_main, "classify_all", lambda s, day, sender: seen.append(day))
    api_main.classify_new_replies(None)
    assert seen == [date(2026, 9, 7)]


def test_numero_citato_con_caratteri_jolly_non_trova_fatture(session, make, cfg, tenant,
                                                             customer):  # fmt: skip
    """I numeri citati vengono dal testo del cliente (letto dal modello): «%» o «_» non sono
    caratteri jolly. «2349» senza anno resta un prefisso fino alla barra."""
    from app.replies.actions import ReplyHandler

    make.invoice(customer, "100.00", number="2349/2026")
    handler = ReplyHandler(session, cfg, tenant)
    assert [i.number for i in handler.find_invoices(customer.id, ["2349"])] == ["2349/2026"]
    for ref in ("%", "_349", "23%"):
        assert handler.find_invoices(customer.id, [ref]) == []
