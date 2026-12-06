"""Interfaccia web, passo 5c: incassi (coda, abbinamento a mano, movimenti, IBAN, estratti)."""

import json
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.models import Allocation, CustomerBankAccount, Event, ReconciliationResult
from app.models.enums import AllocationStatus, BankAccountStatus, ReconciliationOutcome
from app.models.views import installment_balance as ib
from app.reconciliation.engine import reconcile
from web import auth
from web import context as web_context
from web import main as web

D = Decimal
Out = ReconciliationOutcome
DAY = date(2026, 5, 11)
PASSWORD = "una-password-lunga"
WHO = "giulia@lorvani.example"
OTHER_IBAN = "IT02L1234512345123456789012"
HEADER = (
    "Data contabile;Data valuta;Dare;Avere;Divisa;Descrizione operazione;Causale;"
    "Ordinante/Beneficiario;IBAN controparte;Riferimento banca\n"
)


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg):
    return sync_tenant(session, cfg)


@pytest.fixture
def rossi(make, tenant):
    return make.customer(tenant, legal_name="Rossi Impianti S.r.l.")


@pytest.fixture
def pay(make, tenant, cfg):
    def _pay(amount, description, payer="ROSSI IMPIANTI", iban=OTHER_IBAN, **kw):
        fields = dict(account_iban=cfg.bank_accounts[0].iban, description=description,
                      operation="BONIFICO SEPA A VOSTRO FAVORE", payer_name=payer,
                      payer_iban=iban, booking_date=date(2026, 5, 8))  # fmt: skip
        return make.payment(tenant, amount, **(fields | kw))

    return _pay


@pytest.fixture
def client(session, monkeypatch):
    def test_db():
        yield session

    monkeypatch.setenv("SOLLECITO_OGGI", DAY.isoformat())
    web.FAILS.clear()
    api.app.dependency_overrides[web_context.db] = test_db
    try:
        yield TestClient(api.app, follow_redirects=False)
    finally:
        api.app.dependency_overrides.clear()


def log_in(client, session, tenant, role="operator") -> dict:
    auth.add_user(session, tenant, WHO, "Giulia Ferri", role, PASSWORD)
    client.post("/accedi", data={"email": WHO, "password": PASSWORD})
    csrf = client.get("/").text.split('"X-CSRF-Token": "')[1].split('"')[0]
    return {"X-CSRF-Token": csrf, "HX-Request": "true"}


def toast(r) -> tuple[str, str]:
    t = json.loads(r.headers["HX-Trigger"])["toast"]
    return t["text"], t["kind"]


def result_of(session, tx) -> ReconciliationResult:
    session.expire_all()
    return session.scalar(
        select(ReconciliationResult).where(ReconciliationResult.bank_transaction_id == tx.id)
    )


def residual(session, installment) -> Decimal:
    return session.scalar(select(ib.c.residual).where(ib.c.installment_id == installment.id))


def test_proposta_confermata(client, session, cfg, tenant, rossi, make, pay):
    inv = make.invoice(rossi, "500.00", number="91/2026")
    tx = pay("490.00", "Bonifico fornitore")
    reconcile(session, cfg, tenant)
    assert result_of(session, tx).outcome == Out.PROPOSED
    h = log_in(client, session, tenant)
    page = client.get("/incassi").text
    for text in ("Da confermare", "Rossi Impianti S.r.l.", "91/2026", "490,00 €",
                 "Bonifico fornitore", "Conferma l'abbinamento"):  # fmt: skip
        assert text in page
    r = client.post(f"/incassi/{tx.id}/conferma", headers=h)
    assert toast(r) == ("Abbinamento confermato su 1 rata", "ok")
    assert result_of(session, tx).decided_by == WHO
    assert residual(session, inv.installments[0]) == D("10.00")


def test_rifiuto_poi_abbinamento_a_mano(client, session, cfg, tenant, rossi, make, pay):
    make.invoice(rossi, "500.00", number="91/2026")
    tx = pay("490.00", "Bonifico fornitore")
    reconcile(session, cfg, tenant)  # propone la 91/2026
    inv = make.invoice(rossi, "300.00", "300.00", number="92/2026")
    h = log_in(client, session, tenant)
    r = client.post(f"/incassi/{tx.id}/rifiuta", headers=h, data={"motivo": " "})
    assert toast(r) == ("Non fatto: serve il motivo", "err")
    r = client.post(f"/incassi/{tx.id}/rifiuta", headers=h, data={"motivo": "non è di Rossi"})
    assert toast(r)[1] == "ok", toast(r)
    assert result_of(session, tx).outcome == Out.QUEUED
    assert "Abbina a mano" in r.text and "data-alloc" in r.text

    first, second = inv.installments
    lines = client.get(f"/incassi/{tx.id}/rate?cliente={rossi.id}").text
    assert f'value="{first.id}"' in lines and "300,00 €" in lines

    def abbina(**extra):
        data = {"cliente": str(rossi.id)} | extra
        return client.post(f"/incassi/{tx.id}/abbina", headers=h, data=data)

    assert "scegli almeno una rata" in toast(abbina())[0]
    r = abbina(rata=str(first.id), **{f"importo-{first.id}": "300,01"})
    assert "supera il residuo" in toast(r)[0]
    r = abbina(rata=[str(first.id), str(second.id)])  # 600 su un movimento di 490
    assert "supera il movimento" in toast(r)[0]
    assert not session.scalars(select(Allocation).where(
        Allocation.bank_transaction_id == tx.id)).all()  # fmt: skip
    r = abbina(rata=[str(first.id), str(second.id)], **{f"importo-{second.id}": "190,00"})
    assert toast(r) == ("Incasso abbinato a 2 rate", "ok")
    assert residual(session, first) == D("0.00") and residual(session, second) == D("110.00")
    assert result_of(session, tx).outcome == Out.MATCHED

    moves = client.get("/incassi?scheda=movimenti&stato=abbinati").text
    assert "Annulla abbinamento" in moves and "92/2026" in moves
    r = client.post(f"/incassi/{tx.id}/annulla", headers=h, data={"motivo": "cliente sbagliato"})
    assert toast(r)[1] == "ok" and residual(session, first) == D("300.00")
    cancelled = session.scalars(select(Allocation).where(Allocation.bank_transaction_id == tx.id))
    assert {(a.status, a.cancelled_by) for a in cancelled} == {(AllocationStatus.CANCELLED, WHO)}


def test_non_paga_fatture(client, session, cfg, tenant, make, pay):
    scrap = pay("99.00", "Rottami", payer="RECUPERI SRL", iban=None)
    reconcile(session, cfg, tenant)
    h = log_in(client, session, tenant)
    assert "Cliente non riconosciuto" in client.get("/incassi").text
    r = client.post(f"/incassi/{scrap.id}/ignora", headers=h, data={"motivo": "vendita rottami"})
    assert toast(r)[1] == "ok" and result_of(session, scrap).outcome == Out.IGNORED
    assert "Tutto in ordine" in r.text


def test_dalla_fattura_solo_il_suo_cliente(client, session, cfg, tenant, rossi, make, pay):
    inv = make.invoice(rossi, "500.00", number="91/2026")
    other = make.customer(tenant, legal_name="Verdi S.r.l.")
    make.invoice(other, "800.00", number="95/2026")
    pay("490.00", "Bonifico fornitore")
    pay("790.00", "Bonifico", payer="VERDI SRL", iban="IT60X0542811101000000999999")
    reconcile(session, cfg, tenant)
    log_in(client, session, tenant)
    page = client.get(f"/incassi?fattura={inv.id}").text
    assert "Incassi per la fattura 91/2026" in page and "Rossi Impianti" in page
    assert "790,00 €" not in page
    assert "790,00 €" in client.get("/incassi").text


def test_iban_da_confermare(client, session, tenant, rossi):
    row = CustomerBankAccount(
        tenant_id=tenant.id,
        customer_id=rossi.id,
        iban=OTHER_IBAN,
        status=BankAccountStatus.SUGGESTED,
        note="pagatore del gruppo",
    )
    session.add(row)
    session.flush()
    h = log_in(client, session, tenant)
    assert OTHER_IBAN in client.get("/incassi?scheda=iban").text
    r = client.post(f"/incassi/iban/{row.id}/conferma", headers=h)
    session.refresh(row)
    assert toast(r)[1] == "ok" and (row.status, row.decided_by) == ("confirmed", WHO)
    assert client.post(f"/incassi/iban/{row.id}/boh", headers=h).status_code == 404


def test_caricamento_estratto_idempotente(client, session, tenant, rossi, make):
    make.invoice(rossi, "500.00", number="91/2026")
    h = log_in(client, session, tenant)
    body = HEADER + "08/05/2026;08/05/2026;;500,00;EUR;BONIFICO;Saldo fattura 91/2026;" \
                    "ROSSI IMPIANTI;IT02L1234512345123456789012;R1\n"  # fmt: skip
    files = {"file": ("estratto_conto_orobica_2026-05-08.csv", body.encode(), "text/csv")}
    r = client.post("/incassi/estratti", headers=h, files=files)
    text, kind = toast(r)
    assert kind == "ok" and text.startswith("1 estratto importato")
    page = client.get("/incassi?scheda=estratti").text
    assert "al 08/05/2026" in page
    again = client.post("/incassi/estratti", headers=h, files=files)
    assert toast(again)[0].startswith("1 già presente")
    bad = client.post("/incassi/estratti", headers=h,
                      files={"file": ("foto.png", b"x", "image/png")})  # fmt: skip
    assert toast(bad)[1] == "err"


def test_sblocco_estratto_e_riconcilia(client, session, cfg, tenant):
    account = cfg.bank_accounts[0]
    block = Event(tenant_id=tenant.id, actor_type="system", actor="importer",
                  event_type="bank_statement_broken", reason="saldi che non quadrano",
                  payload={"conto": account.key, "iban": account.iban,
                           "tipo": "quadratura"})  # fmt: skip
    session.add(block)
    session.flush()
    h = log_in(client, session, tenant)
    page = client.get("/incassi?scheda=estratti").text
    assert "saldi che non quadrano" in page and "Solleciti fermi" in page
    r = client.post(f"/incassi/blocchi/{block.id}/sblocca", headers=h,
                    data={"motivo": "reimportato", "nota": ""})  # fmt: skip
    assert "nota" in toast(r)[0]
    r = client.post(f"/incassi/blocchi/{block.id}/sblocca", headers=h,
                    data={"motivo": "reimportato",
                          "nota": "ricaricato il file corretto"})  # fmt: skip
    assert toast(r)[1] == "ok"
    released = session.scalars(select(Event).where(
        Event.event_type == "bank_statement_block_released")).one()  # fmt: skip
    assert released.actor == WHO
    r = client.post("/incassi/riconcilia", headers=h)
    assert toast(r)[0].startswith("Riconciliazione:")


def test_incassi_in_sola_lettura(client, session, cfg, tenant, make, pay):
    tx = pay("99.00", "Rottami", payer="RECUPERI SRL", iban=None)
    reconcile(session, cfg, tenant)
    h = log_in(client, session, tenant, role="viewer")
    page = client.get("/incassi").text
    assert "Riconcilia ora" not in page and "Segna come non pertinente" not in page
    for path in (f"/incassi/{tx.id}/ignora", "/incassi/riconcilia", "/incassi/estratti"):
        assert client.post(path, headers=h, data={"motivo": "x"}).status_code == 403
    # il ruolo si controlla prima di tutto: anche un'azione che non esiste è rifiutata così
    assert client.post(f"/incassi/{tx.id}/boh", headers=h).status_code == 403
