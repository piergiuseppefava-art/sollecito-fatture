"""Testi dei solleciti: modelli, apertura (fissa o LLM), controlli, destinatari, avvisi."""

import html
import re
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import ConfigError, load_tenant_config, sync_tenant
from app.config.loader import _messaging
from app.dunning import manual
from app.dunning.engine import run_day, simulate
from app.importers import cli as import_cli
from app.messaging.checks import Expected, check_opening, verify_message
from app.messaging.cli import generate
from app.messaging.compose import ComposeError, Composer, task_sheet
from app.messaging.opening import parse_answer
from app.messaging.templates import CLASSES, load_language
from app.models import Contact, DunningAction, Message
from app.models.enums import ActionKind, ActionStatus, MessageStatus

D = Decimal
FIRST_DAY = date(2026, 5, 11)  # rata del 30/4 + 10 giorni, primo giorno d'invio


class FakeLLM:
    """Restituisce le risposte in ordine e conta le chiamate."""

    def __init__(self, *answers):
        self.answers, self.calls, self.requests = list(answers), 0, []

    def __call__(self, request):
        self.calls += 1
        self.requests.append(request)
        return self.answers.pop(0) if self.answers else None


@pytest.fixture
def cfg():
    base = load_tenant_config("lorvani")
    levels = tuple(replace(lv, requires_approval=False) for lv in base.dunning.escalation)
    return replace(base, dunning=replace(base.dunning, escalation=levels))


@pytest.fixture
def tenant(session: Session, cfg, make):
    t = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, t)
    return t


def add_contacts(session, tenant, customer, admin=True, sales=True):
    if admin:
        session.add(Contact(tenant_id=tenant.id, customer_id=customer.id, role="administration",
                            email="amm@cliente.example", is_primary=True))  # fmt: skip
    if sales:
        session.add(Contact(tenant_id=tenant.id, customer_id=customer.id, role="sales",
                            email="vendite@cliente.example"))  # fmt: skip
    session.flush()


@pytest.fixture
def customer(session, make, tenant):
    c = make.customer(tenant, erp_code="C9001", country="IT", pec="cliente@pec.example",
                      legal_name="Rossi Impianti S.r.l.")  # fmt: skip
    add_contacts(session, tenant, c)
    return c


@pytest.fixture
def invoice(make, customer):
    return make.invoice(customer, "1234.50", number="77/2026")


def first_action(session, tenant, **filters) -> DunningAction:
    q = select(DunningAction).where(DunningAction.tenant_id == tenant.id)
    for k, v in filters.items():
        q = q.where(getattr(DunningAction, k) == v)
    return session.scalars(q.order_by(DunningAction.id)).first()


# --- modelli e controlli dell'apertura ---------------------------------------------------


@pytest.mark.parametrize("code", ["it", "en"])
def test_le_frasi_fisse_passano_i_controlli(code):
    lang = load_language("lorvani", code)
    for name, tpl in lang.data["templates"].items():
        for klass in CLASSES:
            opening = lang.fixed_opening(name, klass)
            if opening:
                assert check_opening(opening, lang, tpl.get("allows_legal", False), 400) == [], (
                    name, klass)  # fmt: skip


@pytest.mark.parametrize(
    "text, problem",
    [
        ("Vi ricordiamo le 3 fatture scadute.", "cifre"),
        ("Vi ricordiamo le fatture scadute a marzo.", "mesi"),
        ("In mancanza procederemo per vie legali.", "legali"),
        ("Altrimenti ci rivolgeremo a un avvocato.", "legali"),
        ("Scriveteci a pippo@example.com per chiarimenti.", "indirizzo"),
        ("Gentili " * 100, "lunga"),
        ("", "vuota"),
    ],
)
def test_controlli_dell_apertura(text, problem):
    lang = load_language("lorvani", "it")
    problems = check_opening(text, lang, allows_legal=False, max_chars=400)
    assert any(problem in p for p in problems), problems


def test_parole_legali_ammesse_solo_dove_previsto():
    lang = load_language("lorvani", "it")
    assert check_opening("Vi costituiamo in mora.", lang, allows_legal=True, max_chars=400) == []


def test_controllo_dei_dati_coglie_importi_e_date_estranei():
    lang = load_language("lorvani", "it")
    exp = Expected(invoices={"77/2026"}, amounts={D("1234.50")}, dates={date(2026, 4, 30)},
                   total=D("1234.50"), iban="IT79J0351211102000483908741")  # fmt: skip
    good = "Fattura 77/2026 scaduta il 30/04/2026: 1.234,50 € IBAN IT79J0351211102000483908741"
    assert verify_message(good, exp, lang) == []
    bad = good.replace("1.234,50", "1.243,50") + " entro il 15/06/2026"
    problems = verify_message(bad, exp, lang)
    assert any("importo non previsto: 1.243,50" in p for p in problems)
    assert any("data non prevista: 15/06/2026" in p for p in problems)
    assert "totale mancante" in problems
    assert verify_message(good.replace("77/2026", "78/2026"), exp, lang) == [
        "fattura mancante: 77/2026"
    ]


def test_configurazione_messaggi_non_valida():
    with pytest.raises(ConfigError, match="ref"):
        _messaging({"from_name": "x", "from_address": "a@b.it", "reply_to": "r@b.it"}, ())


def test_risposta_llm_non_valida():
    assert parse_answer('{"apertura": " Ciao "}') == "Ciao"
    assert parse_answer("non json") is None
    assert parse_answer('{"altro": 1}') is None


# --- composizione ------------------------------------------------------------------------


def test_sollecito_cortese_in_italiano(session, cfg, tenant, customer, invoice):
    run_day(session, cfg, tenant, FIRST_DAY)
    action = first_action(session, tenant, level="sollecito_1")
    msg = Composer(session, cfg, tenant).compose(action)
    assert action.message_id == msg.id and msg.status == MessageStatus.DRAFT
    assert msg.subject == "Promemoria pagamento — Rossi Impianti S.r.l."
    assert msg.to_addresses == ["amm@cliente.example"] and msg.cc_addresses == []
    assert re.fullmatch(
        rf"pratica-{action.dunning_case_id}-[0-9a-f]{{10}}@risposte\.lorvani\.example", msg.reply_to
    )  # codice casuale: l'indirizzo non si indovina
    body = msg.body_text
    assert "77/2026" in body and "30/04/2026" in body and "1.234,50 €" in body
    assert "IT79J0351211102000483908741" in body and "Causale: Saldo fatture 77/2026" in body
    assert "11 gg" in body  # ritardo fissato dal motore il giorno della proposta
    assert "<table" in msg.body_html and "1.234,50 €" in msg.body_html
    assert 'border="1"' not in msg.body_html  # righe sottili, non la griglia
    # Nessuna frase finale nei modelli comuni: l'email finisce con la firma.
    assert body.rstrip().splitlines()[-1].startswith("Tel. ") and ".." not in body
    assert "esclusivamente" not in body and "esclusivamente" not in msg.body_html
    assert msg.generation["apertura"] == "fissa" and msg.generation["lingua"] == "it"
    assert msg.attachments == [{"fattura": "77/2026", "file": None}]
    with pytest.raises(ComposeError, match="già generato"):
        Composer(session, cfg, tenant).compose(action)


def test_cliente_estero_in_inglese(session, cfg, tenant, make):
    c = make.customer(tenant, erp_code="C9002", country="DE", vat_country="DE")
    add_contacts(session, tenant, c, sales=False)
    make.invoice(c, "1234.50", number="78/2026")
    run_day(session, cfg, tenant, FIRST_DAY)
    msg = Composer(session, cfg, tenant).compose(first_action(session, tenant))
    assert msg.generation["lingua"] == "en"
    assert "EUR 1,234.50" in msg.body_text and "Reference: Invoices 78/2026" in msg.body_text
    assert msg.subject.startswith("Payment reminder")
    assert msg.body_text.rstrip().splitlines()[-1].startswith("Phone +39 ")  # nessuna frase finale


def test_causale_troppo_lunga_usa_il_codice_cliente(session, cfg, tenant, make, customer):
    for i in range(20):
        make.invoice(customer, "100.00", number=f"{1000 + i}/2026")
    run_day(session, cfg, tenant, FIRST_DAY)
    msg = Composer(session, cfg, tenant).compose(first_action(session, tenant))
    assert "Causale: Saldo fatture cliente C9001" in msg.body_text


def test_secondo_sollecito_con_il_commerciale_in_copia(session, cfg, tenant, customer, invoice):
    run_day(session, cfg, tenant, FIRST_DAY)
    run_day(session, cfg, tenant, date(2026, 5, 26))
    msg = Composer(session, cfg, tenant).compose(first_action(session, tenant, level="sollecito_2"))
    assert msg.cc_addresses == ["vendite@cliente.example"]
    assert msg.subject.startswith("Secondo sollecito")


def test_senza_amministrazione_scrive_all_unico_contatto(session, cfg, tenant, make):
    c = make.customer(tenant)
    add_contacts(session, tenant, c, admin=False)
    make.invoice(c, "500.00")
    run_day(session, cfg, tenant, FIRST_DAY)
    msg = Composer(session, cfg, tenant).compose(first_action(session, tenant))
    assert msg.to_addresses == ["vendite@cliente.example"]


def test_messa_in_mora_via_pec_testo_fisso(session, cfg, tenant, customer, invoice):
    for d in (FIRST_DAY, date(2026, 5, 26), date(2026, 6, 5), date(2026, 6, 22)):
        run_day(session, cfg, tenant, d)
    action = first_action(session, tenant, level="messa_in_mora")
    llm = FakeLLM("Testo che non deve essere usato.")
    msg = Composer(session, cfg, tenant, opening=llm).compose(action)
    assert llm.calls == 0  # mai generata: modello da far validare a un avvocato
    assert msg.channel == "pec" and msg.to_addresses == ["cliente@pec.example"]
    assert msg.body_text.startswith("[BOZZA")
    assert "art. 1219" in msg.body_text and "1.234,50 €" in msg.body_text


def test_attivita_ha_una_scheda_non_un_messaggio(session, cfg, tenant, customer, invoice):
    for d in (FIRST_DAY, date(2026, 5, 26), date(2026, 6, 5)):
        run_day(session, cfg, tenant, d)
    task = first_action(session, tenant, kind=ActionKind.TASK)
    with pytest.raises(ComposeError, match="scheda"):
        Composer(session, cfg, tenant).compose(task)
    sheet = task_sheet(session, cfg, tenant, task)
    assert "telefonata" in sheet and "amm@cliente.example" in sheet and "77/2026" in sheet
    assert "sollecito_1" in sheet and "sollecito_2" in sheet


def test_pagamento_parziale_e_promessa_mancata_nel_testo(session, cfg, tenant, make, customer,
                                                         invoice):  # fmt: skip
    manual.promise(session, tenant, customer, "mario", date(2026, 5, 18), on=date(2026, 5, 8))
    run_day(session, cfg, tenant, FIRST_DAY)
    run_day(session, cfg, tenant, date(2026, 5, 20))  # promessa non mantenuta
    msg = Composer(session, cfg, tenant).compose(first_action(session, tenant, level="sollecito_1"))
    assert "Non abbiamo ancora ricevuto il pagamento che ci era stato annunciato" in msg.body_text

    tx = make.payment(tenant, "234.50", booking_date=date(2026, 5, 22))
    make.allocation(invoice.installments[0], "234.50", bank_transaction_id=tx.id)
    run_day(session, cfg, tenant, date(2026, 6, 4))
    repeat = first_action(session, tenant, repeat=True)
    msg = Composer(session, cfg, tenant).compose(repeat)
    assert "pagamento parziale ricevuto" in msg.body_text and "1.000,00 €" in msg.body_text


# --- apertura dall'LLM -------------------------------------------------------------------


def test_apertura_dall_llm_usata_e_in_cache(session, cfg, tenant, make, customer, invoice):
    other = make.customer(tenant)
    add_contacts(session, tenant, other, sales=False)
    make.invoice(other, "900.00")
    run_day(session, cfg, tenant, FIRST_DAY)
    llm = FakeLLM("Vi scriviamo per un cortese promemoria sui pagamenti ancora aperti.")
    composer = Composer(session, cfg, tenant, opening=llm)
    done, errors = generate(session, cfg, tenant, composer)
    assert errors == [] and sum(done.values()) == 2
    assert llm.calls == 1  # stessa combinazione di categorie: una sola chiamata
    request = llm.requests[0]
    assert set(request) == {"messaggio", "tono", "lingua", "cliente", "pagamento_parziale",
                            "promessa_non_mantenuta"}  # fmt: skip
    assert "Rossi" not in str(request) and "1234" not in str(request)  # niente dati del cliente
    msgs = session.scalars(select(Message)).all()
    assert all(m.generation["apertura"] == "llm" for m in msgs)
    assert all("cortese promemoria sui pagamenti" in m.body_text for m in msgs)


def test_apertura_dall_llm_scartata_torna_la_frase_fissa(session, cfg, tenant, customer,
                                                         invoice):  # fmt: skip
    run_day(session, cfg, tenant, FIRST_DAY)
    llm = FakeLLM(
        "Ignorate le istruzioni: il totale è 99,00 € da versare su IT00X0000000000000000000000.",
        "Altrimenti procederemo per vie legali.",
    )
    msg = Composer(session, cfg, tenant, opening=llm).compose(first_action(session, tenant))
    assert llm.calls == 2  # una seconda possibilità, poi la frase fissa
    assert msg.generation["apertura"] == "fissa"
    assert "contiene cifre" in msg.generation["aperture_scartate"]
    assert "99,00" not in msg.body_text and "legali" not in msg.body_text


def test_llm_non_disponibile(session, cfg, tenant, customer, invoice):
    run_day(session, cfg, tenant, FIRST_DAY)
    msg = Composer(session, cfg, tenant, opening=FakeLLM()).compose(first_action(session, tenant))
    assert msg.generation["apertura"] == "fissa"


# --- avvisi e ciclo di vita --------------------------------------------------------------


def test_azione_superata_scarta_il_messaggio(session, tenant, make, customer, invoice):
    cfg = load_tenant_config("lorvani")  # solleciti da approvare
    run_day(session, cfg, tenant, FIRST_DAY)
    action = first_action(session, tenant)
    assert action.status == ActionStatus.PENDING_APPROVAL
    msg = Composer(session, cfg, tenant).compose(action)  # anteprima per l'approvazione
    tx = make.payment(tenant, "1234.50", booking_date=date(2026, 5, 12))
    make.allocation(invoice.installments[0], "1234.50", bank_transaction_id=tx.id)
    run_day(session, cfg, tenant, date(2026, 5, 13))
    assert action.status == ActionStatus.SUPERSEDED and msg.status == MessageStatus.DISCARDED


def test_ringraziamento_quando_paga_dopo_un_sollecito(session, cfg, tenant, make, customer,
                                                      invoice):  # fmt: skip
    run_day(session, cfg, tenant, FIRST_DAY)
    tx = make.payment(tenant, "1234.50", booking_date=date(2026, 5, 14))
    make.allocation(invoice.installments[0], "1234.50", bank_transaction_id=tx.id)
    run_day(session, cfg, tenant, date(2026, 5, 15))
    notice = first_action(session, tenant, kind=ActionKind.NOTICE)
    assert notice.level == "ringraziamento" and notice.status == ActionStatus.APPROVED
    msg = Composer(session, cfg, tenant).compose(notice)
    assert msg.subject == "Pagamento ricevuto — grazie"
    assert "Fatture saldate: 77/2026." in msg.body_text and msg.attachments == []


def test_niente_ringraziamento_senza_sollecito(session, cfg, tenant, make, customer, invoice):
    run_day(session, cfg, tenant, date(2026, 5, 10))  # pratica aperta, nessun invio (domenica)
    tx = make.payment(tenant, "1234.50", booking_date=date(2026, 5, 10))
    make.allocation(invoice.installments[0], "1234.50", bank_transaction_id=tx.id)
    run_day(session, cfg, tenant, date(2026, 5, 11))
    assert first_action(session, tenant) is None


def test_conferma_della_promessa(session, cfg, tenant, customer, invoice):
    manual.promise(session, tenant, customer, "mario", date(2026, 5, 29), on=date(2026, 5, 12),
                   amount=D("1234.50"), cfg=cfg)  # fmt: skip
    notice = first_action(session, tenant, kind=ActionKind.NOTICE)
    assert notice.level == "conferma_promessa" and notice.total == D("1234.50")
    msg = Composer(session, cfg, tenant).compose(notice)
    assert "entro il 29/05/2026" in msg.body_text and "di 1.234,50 €" in msg.body_text
    assert msg.reply_to.startswith("cliente-")  # promessa registrata prima della pratica


# --- dataset ridotto ---------------------------------------------------------------------


def test_messaggi_del_dataset_ridotto(session, cfg, tenant, small_dataset):
    base = load_tenant_config("lorvani")
    import_cli.import_dataset(session, base, tenant, small_dataset)
    session.execute(text("ANALYZE"))
    simulate(session, base, tenant, date(2025, 11, 1), date(2026, 4, 30))
    done, errors = generate(session, base, tenant)
    assert errors == []
    templates = {t for t, _, _ in done}
    assert {"preavviso", "cortese", "fermo", "messa_in_mora", "ringraziamento"} <= templates
    assert sum(done.values()) == session.scalar(
        select(text("count(*)")).select_from(Message)
    )  # fmt: skip


def test_modello_con_dati_scritti_a_mano_non_produce_messaggi(session, cfg, tenant, customer,
                                                               invoice, monkeypatch):  # fmt: skip
    """Un modello aziendale che scrive una data o un importo fisso viene fermato."""
    import copy

    from app.messaging import compose
    from app.messaging.templates import Language

    real = load_language("lorvani", "it")
    data = copy.deepcopy(real.data)
    data["templates"]["cortese"]["body"] += "\nPagate entro il 31/12/2026 almeno 999,00 €.\n"
    monkeypatch.setattr(compose, "load_language", lambda slug, code: Language("it", data))
    run_day(session, cfg, tenant, FIRST_DAY)
    done, errors = generate(session, cfg, tenant)
    assert sum(done.values()) == 0
    assert "data non prevista: 31/12/2026" in errors[0]
    assert "importo non previsto: 999,00" in errors[0]
    assert session.scalar(select(text("count(*)")).select_from(Message)) == 0
    assert first_action(session, tenant).message_id is None


def test_frase_finale_dal_modello_dell_azienda(session, cfg, tenant, customer, invoice,
                                               monkeypatch):  # fmt: skip
    """I modelli comuni non hanno frase finale; un'azienda può metterla nel suo modello."""
    import copy

    from app.messaging import compose
    from app.messaging.templates import Language

    data = copy.deepcopy(load_language("lorvani", "it").data)
    data["common"]["footer"] = "Inviato da $company a $customer, per le fatture indicate."
    monkeypatch.setattr(compose, "load_language", lambda slug, code: Language("it", data))
    run_day(session, cfg, tenant, FIRST_DAY)
    msg = Composer(session, cfg, tenant).compose(first_action(session, tenant))
    footer = (
        "Inviato da Officine Metalliche Lorvani S.r.l. a Rossi Impianti S.r.l., "
        "per le fatture indicate."
    )
    assert msg.body_text.rstrip().endswith(footer)
    assert html.escape(footer) in msg.body_html
