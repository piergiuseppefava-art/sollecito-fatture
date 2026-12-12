"""Interfaccia web, passo 4: pagina Solleciti, scheda del sollecito, modifica, approvazione."""

import json
import re
from datetime import date, timedelta
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import pipeline
from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.dunning import personalized
from app.dunning.engine import DunningError, approve
from app.dunning.manual import dispute_invoice, promise
from app.messaging.edit import EditError, edit_message, fill_variables, prepare_edit
from app.models import Contact, DunningAction, Event, Message
from app.models.enums import ActionKind, ActionStatus, MessageChannel, MessageStatus
from app.reporting.dunning import action_rows, group_counts
from app.sending.transport import SendResult
from web import auth
from web import context as web_context
from web.views import dunning as view

DAY = date(2026, 5, 11)  # lunedì, giorno d'invio: rata del 30/4 + 10 giorni
PASSWORD = "una-password-lunga"


class FakeSender:
    def __init__(self):
        self.sent: list[EmailMessage] = []

    def send(self, email: EmailMessage) -> SendResult:
        self.sent.append(email)
        return SendResult(email["Message-ID"])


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
def proposal(session, cfg, tenant, customer, make):
    """Un primo sollecito proposto dal motore, con il testo in bozza."""
    make.invoice(customer, "1000.00", number="91/2026", issue_date=date(2026, 3, 1))
    pipeline.run_engine(session, cfg, tenant, DAY)
    pipeline.compose_messages(session, cfg, tenant)
    action = session.scalars(select(DunningAction)).one()
    assert action.status == ActionStatus.PENDING_APPROVAL and action.message_id
    return action


@pytest.fixture
def sender(monkeypatch):
    fake = FakeSender()
    monkeypatch.setattr(view, "sender_from_env", lambda: fake)
    return fake


@pytest.fixture
def client(session, monkeypatch):
    def test_db():
        yield session

    monkeypatch.setenv("SOLLECITO_OGGI", DAY.isoformat())
    api.app.dependency_overrides[web_context.db] = test_db
    try:
        yield TestClient(api.app, follow_redirects=False)
    finally:
        api.app.dependency_overrides.clear()


def log_in(client, session, tenant, role="operator") -> dict:
    auth.add_user(session, tenant, "giulia@lorvani.example", "Giulia Ferri", role, PASSWORD)
    client.post("/accedi", data={"email": "giulia@lorvani.example", "password": PASSWORD})
    csrf = client.get("/").text.split('"X-CSRF-Token": "')[1].split('"')[0]
    return {"X-CSRF-Token": csrf, "HX-Request": "true"}


def toast(r) -> tuple[str, str]:
    t = json.loads(r.headers["HX-Trigger"])["toast"]
    return t["text"], t["kind"]


def from_card(h: dict, action_id: int) -> dict:
    return h | {"HX-Current-URL": f"http://testserver/solleciti/{action_id}"}


# --- dati ------------------------------------------------------------------------------------


def test_gruppi_e_righe(session, cfg, tenant, proposal):
    assert group_counts(session, tenant.id, DAY) == {"approvare": 1, "pronti": 0,
                                                     "attivita": 0, "inviati": 0}  # fmt: skip
    (r,) = action_rows(session, cfg, tenant.id, DAY, "approvare")
    assert (r.customer_name, [n for _, n in r.invoices], str(r.total)) == (
        "Rossi Impianti S.r.l.",
        ["91/2026"],
        "1000.00",
    )
    assert (r.level, r.rank, r.channel, r.recipients) == (
        "Sollecito 1",
        1,
        "email",
        ["amm@rossi.example"],
    )
    assert r.days_overdue == (DAY - date(2026, 4, 30)).days and not r.manual
    # prima del giorno proposto non si vede: le date sono quelle di lavoro
    assert action_rows(session, cfg, tenant.id, DAY - timedelta(days=1), "approvare") == []


def test_variabili_sostituite_dal_codice(session, cfg, tenant, proposal):
    msg = session.get(Message, proposal.message_id)
    d = prepare_edit(session, cfg, tenant, proposal, "Fatture {fatture}",
                     "Gentile {cliente}, restano {importo} (scadenza {scadenza}, "
                     "{giorni_ritardo} giorni). Fatture: {fatture}. IBAN {iban}. "
                     "{ignota}")  # fmt: skip
    assert d.problems == []
    assert d.subject == "Fatture 91/2026"
    assert "Rossi Impianti S.r.l." in d.body_text and "1.000,00 €" in d.body_text
    assert "30/04/2026" in d.body_text and d.values["iban"] in d.body_text
    assert "{ignota}" in d.body_text  # solo le variabili previste
    assert fill_variables("{importo}", {"importo": "x"}) == "x"
    # testo cambiato ma con la tabella del codice: nell'HTML torna la tabella vera
    kept = prepare_edit(
        session, cfg, tenant, proposal, msg.subject, "Buongiorno.\n\n" + msg.body_text
    )
    assert (
        kept.problems == []
        and "<table" in kept.body_html
        and "<p>Buongiorno.</p>" in kept.body_html
    )
    # un importo scritto a mano e sbagliato non passa, e non si salva
    bad = prepare_edit(session, cfg, tenant, proposal, "x", "Pagate 999,00 sulla 91/2026")
    assert any("importo non previsto" in p for p in bad.problems)
    with pytest.raises(EditError):
        edit_message(session, cfg, tenant, proposal, "x", "Pagate 999,00 sulla 91/2026", "giulia")
    assert session.get(Message, proposal.message_id).body_text == msg.body_text


# --- pagina -----------------------------------------------------------------------------------


def test_pagina_si_apre_dove_ce_lavoro(client, session, tenant, proposal):
    log_in(client, session, tenant)
    r = client.get("/solleciti")
    assert r.status_code == 200
    for text in ("Da approvare", "Pronti da inviare", "Attività", "Inviati", "Rossi Impianti",
                 "91/2026", "amm@rossi.example", "Sollecito 1",
                 "Approva i selezionati"):  # fmt: skip
        assert text in r.text
    assert "<script>" not in r.text
    assert client.get("/solleciti?scheda=inviati").status_code == 200
    assert "Nessun sollecito inviato" in client.get("/solleciti?scheda=inviati").text


def test_scheda_del_sollecito(client, session, tenant, proposal):
    log_in(client, session, tenant)
    r = client.get(f"/solleciti/{proposal.id}")
    assert r.status_code == 200
    for text in ("Dati calcolati dal codice", "IBAN per il pagamento", "Anteprima",
                 'sandbox=""', "Approva e invia ora", "Rimanda", "Scarta",
                 'data-insert="{importo}"', "Salva il testo"):  # fmt: skip
        assert text in r.text
    assert client.get("/solleciti/999999").status_code == 404


def test_anteprima_senza_salvare(client, session, tenant, proposal):
    h = log_in(client, session, tenant)
    before = session.get(Message, proposal.message_id).body_text
    r = client.post(f"/solleciti/{proposal.id}/anteprima", headers=h,
                    data={"oggetto": "Sollecito {fatture}", "testo": "Restano {importo}. "
                          "Fattura {fatture}. IBAN {iban}"})  # fmt: skip
    assert r.status_code == 200 and "Controllo dei dati superato" in r.text
    assert "Sollecito 91/2026" in r.text and "1.000,00" in r.text
    r = client.post(f"/solleciti/{proposal.id}/anteprima", headers=h,
                    data={"oggetto": "x", "testo": "Restano 12,00 euro"})  # fmt: skip
    assert "non passa il controllo" in r.text
    assert session.get(Message, proposal.message_id).body_text == before


def test_salva_e_approva_con_il_testo_sullo_schermo(client, session, tenant, proposal):
    h = from_card(log_in(client, session, tenant), proposal.id)
    text = "Gentile {cliente}, resta {importo} per la fattura {fatture}. IBAN {iban}."
    r = client.post(f"/solleciti/{proposal.id}/approva", headers=h,
                    data={"oggetto": "Promemoria {fatture}", "testo": text})  # fmt: skip
    assert r.status_code == 200 and toast(r)[1] == "ok"
    assert r.headers["HX-Retarget"] == "#shell" and "Approvato, da inviare" in r.text
    session.refresh(proposal)
    assert proposal.status == ActionStatus.APPROVED
    assert proposal.decided_by == "giulia@lorvani.example"
    msg = session.get(Message, proposal.message_id)
    assert msg.subject == "Promemoria 91/2026" and "{" not in msg.body_text
    assert session.scalars(select(Event).where(Event.event_type == "message_edited")).one()


def test_testo_sbagliato_non_approva(client, session, tenant, proposal):
    h = log_in(client, session, tenant)
    r = client.post(f"/solleciti/{proposal.id}/approva", headers=h,
                    data={"oggetto": "x", "testo": "Restano 12,00"})  # fmt: skip
    assert r.status_code == 204 and toast(r)[1] == "err"
    session.refresh(proposal)
    assert proposal.status == ActionStatus.PENDING_APPROVAL


def test_approva_e_invia_ora_solo_questo(client, session, cfg, tenant, proposal, sender, make):
    other = make.customer(tenant, legal_name="Bianchi S.p.A.")
    session.add(Contact(tenant_id=tenant.id, customer_id=other.id, role="administration",
                        email="amm@bianchi.example", is_primary=True))  # fmt: skip
    make.invoice(other, "400.00", number="92/2026", issue_date=date(2026, 3, 1))
    pipeline.run_engine(session, cfg, tenant, DAY)
    pipeline.compose_messages(session, cfg, tenant)
    second = session.scalars(select(DunningAction).where(DunningAction.id != proposal.id)).one()
    approve(session, tenant, second, "giulia@lorvani.example", DAY)
    h = from_card(log_in(client, session, tenant), proposal.id)
    r = client.post(f"/solleciti/{proposal.id}/approva", headers=h, data={"invia": "1"})
    assert toast(r) == ("1 sollecito inviato", "ok")
    assert [e["To"] for e in sender.sent] == ["amm@rossi.example"]  # l'altro aspetta
    session.refresh(proposal)
    session.refresh(second)
    assert proposal.status == ActionStatus.DONE and second.status == ActionStatus.APPROVED
    # poi «Invia ora» dalla scheda Pronti manda gli altri
    r = client.post(
        "/solleciti/invia",
        headers=h | {"HX-Current-URL": "http://testserver/solleciti?scheda=pronti"},
    )
    assert toast(r)[0] == "1 sollecito inviato" and len(sender.sent) == 2
    assert "Nessun sollecito da inviare" in r.text


def test_invio_rispetta_la_sospensione(client, session, tenant, proposal, sender, monkeypatch):
    monkeypatch.setenv("SOLLECITO_INVII_SOSPESI", "1")
    h = log_in(client, session, tenant)
    r = client.post(f"/solleciti/{proposal.id}/approva", headers=h, data={"invia": "1"})
    text, kind = toast(r)
    assert kind == "err" and text.startswith("Approvato, ma non inviato ora") and not sender.sent
    session.refresh(proposal)
    assert proposal.status == ActionStatus.APPROVED  # approvato resta
    assert "Invii sospesi" in client.get("/solleciti?scheda=pronti").text


def test_rimanda_e_scarta(client, session, tenant, proposal):
    h = log_in(client, session, tenant)
    r = client.post(f"/solleciti/{proposal.id}/scarta", headers=h, data={"giorni": "7"})
    assert r.status_code == 204 and "serve il motivo" in toast(r)[0]
    r = client.post(f"/solleciti/{proposal.id}/scarta", headers=h,
                    data={"giorni": "7", "motivo": "chiede qualche giorno"})  # fmt: skip
    assert toast(r) == ("Rimandato: il sistema lo ripropone dal 18/05", "ok")
    session.refresh(proposal)
    assert proposal.status == ActionStatus.DISCARDED
    assert proposal.decision_note == "chiede qualche giorno"


def test_attivita_fatta(client, session, cfg, tenant, proposal):
    proposal.kind, proposal.channel, proposal.level = ActionKind.TASK, None, "telefonata"
    proposal.assign_to, proposal.template = "amministrazione", None
    approve(session, tenant, proposal, "giulia@lorvani.example", DAY)
    h = log_in(client, session, tenant)
    assert "Com'è andata" in client.get("/solleciti").text  # si apre sulle attività
    r = client.post(f"/solleciti/{proposal.id}/fatta", headers=h, data={"esito": " "})
    assert toast(r)[1] == "err"
    r = client.post(f"/solleciti/{proposal.id}/fatta", headers=h,
                    data={"esito": "pagano venerdì"})  # fmt: skip
    assert toast(r) == ("Attività segnata come fatta", "ok")
    session.refresh(proposal)
    assert proposal.status == ActionStatus.DONE
    ev = session.scalars(select(Event).where(Event.event_type == "dunning_task_done")).one()
    assert (ev.actor, ev.reason) == ("giulia@lorvani.example", "pagano venerdì")


def test_pec_lettera_e_segna_inviata(client, session, tenant, proposal):
    proposal.channel = MessageChannel.PEC
    approve(session, tenant, proposal, "giulia@lorvani.example", DAY)
    h = log_in(client, session, tenant)
    page = client.get("/solleciti?scheda=pronti").text
    assert "Lettera" in page and "PEC inviata" in page
    r = client.get(f"/solleciti/{proposal.id}/lettera.pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert "attachment" in r.headers["Content-Disposition"]
    r = client.post(f"/solleciti/{proposal.id}/pec-inviata", headers=h)
    assert toast(r)[1] == "ok"
    session.refresh(proposal)
    assert proposal.status == ActionStatus.DONE
    assert session.get(Message, proposal.message_id).status == MessageStatus.SENT


def test_approvazione_in_blocco(client, session, tenant, proposal):
    h = log_in(client, session, tenant)
    assert toast(client.post("/solleciti/approva", headers=h))[1] == "err"
    r = client.post("/solleciti/approva", headers=h, data={"id": [str(proposal.id), "999999"]})
    assert toast(r) == ("1 sollecito approvato", "ok")
    session.refresh(proposal)
    assert proposal.status == ActionStatus.APPROVED


def test_inviati_con_esito_e_filtri(client, session, cfg, tenant, proposal, sender):
    approve(session, tenant, proposal, "giulia@lorvani.example", DAY)
    view.send(type("C", (), {"db": session, "cfg": cfg, "tenant": tenant, "day": DAY,
                             "login": None})())  # fmt: skip
    log_in(client, session, tenant)
    r = client.get("/solleciti?scheda=inviati")
    assert "Rossi Impianti" in r.text and "Inviato" in r.text
    assert (
        "Rossi"
        not in client.get("/solleciti?scheda=inviati&q=bianchi").text.split('id="dunning-results"')[
            1
        ]
    )
    f = view.HistoryFilters.parse({"q": "rossi", "esito": "boh", "dal": "2026-99-01",
                                   "pagina": "x"})  # fmt: skip
    assert (f.q, f.outcome, f.start, f.page) == ("rossi", "", None, 1)
    assert f.url() == "/solleciti?scheda=inviati&q=rossi"


def test_sola_lettura(client, session, tenant, proposal):
    h = log_in(client, session, tenant, role="viewer")
    page = client.get(f"/solleciti/{proposal.id}").text
    assert "Approva e invia ora" not in page and "Salva il testo" not in page
    for path in ("approva", "scarta", "testo", "invia", "fatta", "pec-inviata"):
        assert client.post(f"/solleciti/{proposal.id}/{path}", headers=h).status_code == 403
    assert client.post("/solleciti/invia", headers=h).status_code == 403
    session.refresh(proposal)
    assert proposal.status == ActionStatus.PENDING_APPROVAL


# --- sollecito personalizzato -----------------------------------------------------------------

WHO = "giulia@lorvani.example"


@pytest.fixture
def two(session, make, customer):
    """Due fatture scadute dello stesso cliente, nessuna azione."""
    a = make.invoice(customer, "1000.00", number="91/2026", issue_date=date(2026, 3, 1))
    b = make.invoice(customer, "250.00", number="95/2026", issue_date=date(2026, 3, 5))
    return a, b


def test_personalizzato_su_una_fattura_approvato_subito(session, cfg, tenant, customer, two):
    a, b = two
    opts = personalized.options(session, cfg, tenant, customer.id, DAY)
    assert opts.can_create and {x.number for x in opts.lines} == {"91/2026", "95/2026"}
    assert opts.suggested == "sollecito_1" and opts.channels == ["email"]
    only_b = {b.installments[0].id}
    action = personalized.create(session, cfg, tenant, customer.id, only_b, "sollecito_2",
                                 "email", WHO, DAY)  # fmt: skip
    assert action.status == ActionStatus.APPROVED and action.decided_by == WHO
    assert str(action.total) == "250.00" and action.level == "sollecito_2"
    msg = session.get(Message, action.message_id)
    assert "95/2026" in msg.body_text and "91/2026" not in msg.body_text
    (row,) = action_rows(session, cfg, tenant.id, DAY, "pronti")
    assert row.manual and row.level == "Sollecito 2"
    ev = session.scalars(select(Event).where(Event.event_type == personalized.MANUAL_EVENT)).one()
    assert (ev.actor, ev.entity_id) == (WHO, action.id)
    # il motore, lo stesso giorno, non lo sostituisce e non ne propone un altro
    pipeline.run_engine(session, cfg, tenant, DAY)
    assert session.scalars(select(DunningAction)).all() == [action]
    assert action.status == ActionStatus.APPROVED
    # niente doppioni: c'è già un sollecito in corso
    with pytest.raises(personalized.ExistingAction) as exc:
        personalized.create(session, cfg, tenant, customer.id, {a.installments[0].id},
                            "sollecito_1", "email", WHO, DAY)  # fmt: skip
    assert exc.value.action_id == action.id
    # nella pratica conta come un passo: i livelli offerti ripartono da qui
    action.status = ActionStatus.DONE
    session.flush()
    assert personalized.options(session, cfg, tenant, customer.id, DAY).levels[0].level == (
        "sollecito_2"
    )


def test_personalizzato_con_i_controlli_del_motore(session, cfg, tenant, customer, two):
    a, b = two
    ids = {a.installments[0].id}
    with pytest.raises(DunningError, match="scegli"):  # rata di un altro o inventata
        personalized.create(session, cfg, tenant, customer.id, {999999}, "sollecito_1",
                            "email", WHO, DAY)  # fmt: skip
    with pytest.raises(DunningError, match="indirizzo"):
        personalized.create(session, cfg, tenant, customer.id, ids, "sollecito_1", "pec",
                            WHO, DAY)  # fmt: skip
    # fattura contestata: non si offre e non si può scegliere
    dispute_invoice(session, tenant, b, WHO, "merce resa", on=DAY)
    opts = personalized.options(session, cfg, tenant, customer.id, DAY)
    assert [x.number for x in opts.lines] == ["91/2026"] and opts.held[0].number == "95/2026"
    with pytest.raises(DunningError):
        personalized.create(session, cfg, tenant, customer.id, {b.installments[0].id},
                            "sollecito_1", "email", WHO, DAY)  # fmt: skip
    # promessa aperta: oggi non si sollecita
    promise(session, tenant, customer, WHO, DAY + timedelta(days=5), on=DAY)
    assert "promessa" in personalized.options(session, cfg, tenant, customer.id, DAY).blocker
    with pytest.raises(DunningError, match="promessa"):
        personalized.create(session, cfg, tenant, customer.id, ids, "sollecito_1", "email",
                            WHO, DAY)  # fmt: skip
    assert session.scalars(select(DunningAction)).all() == []


def test_pagina_nuovo_dalla_fattura(client, session, tenant, customer, two):
    a, b = two
    log_in(client, session, tenant)
    r = client.get(f"/solleciti/nuovo?fattura={b.id}")
    assert r.status_code == 200 and "Rossi Impianti S.r.l." in r.text
    checked = re.findall(r'value="(\d+)" id="rata-\d+"\s*checked', r.text)
    assert checked == [str(b.installments[0].id)]  # solo la fattura da cui si parte
    assert client.get(f"/fatture/{b.id}").text.count(f"/solleciti/nuovo?fattura={b.id}") == 1


def test_anteprima_del_nuovo_non_salva_nulla(client, session, tenant, customer, two):
    a, b = two
    h = log_in(client, session, tenant)
    form = {"cliente": str(customer.id), "rata": [str(a.installments[0].id)],
            "livello": "sollecito_1", "canale": "email", "rigenera": "1"}  # fmt: skip
    r = client.post("/solleciti/nuovo/anteprima", headers=h, data=form)
    assert r.status_code == 200 and "91/2026" in r.text and "Crea e approva" in r.text
    assert "95/2026" not in r.text and 'sandbox=""' in r.text
    assert session.scalars(select(DunningAction)).all() == []
    assert session.scalars(select(Message)).all() == []
    bad = form | {"rigenera": "0", "oggetto": "x", "testo": "Restano 7,00 sulla 91/2026"}
    r = client.post("/solleciti/nuovo/anteprima", headers=h, data=bad)
    assert "non passa il controllo" in r.text
    r = client.post("/solleciti/nuovo/anteprima", headers=h,
                    data=form | {"livello": "telefonata"})  # fmt: skip
    assert "Scheda dell'attività" in r.text
    assert session.scalars(select(DunningAction)).all() == []


def test_crea_approva_e_invia_ora(client, session, tenant, customer, two, sender):
    a, b = two
    h = log_in(client, session, tenant)
    form = {"cliente": str(customer.id), "rata": [str(a.installments[0].id)],
            "livello": "sollecito_1", "canale": "email", "oggetto": "Fattura {fatture}",
            "testo": "Resta {importo} della fattura {fatture}. IBAN {iban}."}  # fmt: skip
    # testo sbagliato: nulla si crea
    r = client.post("/solleciti/nuovo", headers=h, data=form | {"testo": "Pagate 5,00"})
    assert r.status_code == 204 and session.scalars(select(DunningAction)).all() == []
    r = client.post("/solleciti/nuovo", headers=h, data=form | {"invia": "1"})
    action = session.scalars(select(DunningAction)).one()
    assert r.headers["HX-Redirect"] == f"/solleciti/{action.id}"
    assert action.status == ActionStatus.DONE and len(sender.sent) == 1
    assert sender.sent[0]["Subject"] == "Fattura 91/2026"
    # quello è già partito: se ne può creare un altro
    r = client.post(
        "/solleciti/nuovo",
        headers=h,
        data=form | {"rata": [str(b.installments[0].id)], "livello": "sollecito_2"},
    )
    second = session.scalars(select(DunningAction).where(DunningAction.id != action.id)).one()
    assert second.status == ActionStatus.APPROVED
    # ora ce n'è uno in corso: si viene portati lì
    r = client.post("/solleciti/nuovo", headers=h, data=form)
    assert r.headers["HX-Redirect"] == f"/solleciti/{second.id}"


def test_nuovo_in_sola_lettura(client, session, tenant, customer, two):
    h = log_in(client, session, tenant, role="viewer")
    assert "Crea e approva" not in client.get(f"/solleciti/nuovo?cliente={customer.id}").text
    assert client.post("/solleciti/nuovo", headers=h).status_code == 403
    assert client.post("/solleciti/nuovo/anteprima", headers=h).status_code == 403


# --- blocco della giornata -------------------------------------------------------------------


def test_dopo_l_invio_dal_pulsante_la_giornata_prende_il_blocco(client, session, cfg, tenant,
                                                               proposal, sender):  # fmt: skip
    """Il blocco di sessione resterebbe sulla connessione tornata nel pool: il pulsante lo
    libera con pg_advisory_unlock, e la giornata subito dopo lo trova libero."""
    from app.locks import tenant_lock

    approve(session, tenant, proposal, "giulia@lorvani.example", DAY)
    h = log_in(client, session, tenant)
    r = client.post("/solleciti/invia", headers=h)
    assert toast(r)[0] == "1 sollecito inviato"
    with tenant_lock(session.get_bind(), tenant.id) as free:
        assert free is True


def test_pulsante_mentre_la_giornata_lavora(client, session, cfg, tenant, proposal, sender):
    from app.locks import tenant_lock

    approve(session, tenant, proposal, "giulia@lorvani.example", DAY)
    h = log_in(client, session, tenant)
    with tenant_lock(session.get_bind(), tenant.id) as free:
        assert free
        r = client.post("/solleciti/invia", headers=h)
    text, kind = toast(r)
    assert kind == "err" and "giornata in corso" in text and not sender.sent
    session.refresh(proposal)
    assert proposal.status == ActionStatus.APPROVED  # partirà dopo
    r = client.post("/solleciti/invia", headers=h)
    assert toast(r)[0] == "1 sollecito inviato"


def test_pulsante_fuori_dalla_finestra_d_invio(client, session, tenant, proposal, sender,
                                               monkeypatch):  # fmt: skip
    from datetime import datetime, time

    from app import clock
    from app.sending import dispatcher

    monkeypatch.setattr(dispatcher, "current_time",
                        lambda: datetime.combine(DAY, time(19), clock.ROME))  # fmt: skip
    monkeypatch.setattr(dispatcher, "simulated_day", lambda: False)  # il client usa SOLLECITO_OGGI
    approve(session, tenant, proposal, "giulia@lorvani.example", DAY)
    h = log_in(client, session, tenant)
    r = client.post("/solleciti/invia", headers=h)
    text, kind = toast(r)
    assert kind == "err" and "fuori dalla finestra d'invio (08:00-18:00)" in text
    assert not sender.sent
