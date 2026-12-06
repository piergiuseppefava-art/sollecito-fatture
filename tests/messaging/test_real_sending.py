"""Invio reale con Brevo: un account per azienda e nessuna email vera per sbaglio.

Il servizio reale si usa solo se lo chiedono il file dell'azienda (`messaging.delivery`) e il
.env della macchina (`SOLLECITO_AMBIENTE=produzione`, `MAIL_TRANSPORT=brevo`), mai sul
database della demo. Anche allora: domini riservati mai, e nel primo periodo solo gli
indirizzi della lista ammessa, con l'approvazione di tutto. Nessuna connessione vera: il
server SMTP di Brevo è sostituito da `FakeSmtp`.
"""

import os
import smtplib
import ssl
from dataclasses import replace
from datetime import date
from email.message import EmailMessage
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from app.config import ConfigError, load_tenant_config, sync_tenant
from app.dunning import manual
from app.dunning.engine import run_day
from app.messaging.cli import generate
from app.models import Contact, DunningAction, Event, Message
from app.models.enums import ActionKind, ActionStatus, MessageStatus
from app.sending import transport
from app.sending.dispatcher import Outbox, pause_sending
from app.sending.transport import (
    BrevoSender,
    RecipientRefused,
    SendError,
    SmtpSender,
    sender_for,
    sender_from_env,
)

FIRST_DAY = date(2026, 5, 11)
CONFIG = Path("config/tenants/lorvani.yaml")


def delivery(**kw) -> dict:
    return {"provider": "brevo", "live_from": date(2026, 5, 1),
            "allowlist": ["@rossi-impianti.it", "giulia@lorvani.it"]} | kw  # fmt: skip


def load(tmp_path, slug="lorvani", **kw):
    """Il file di Lorvani con `messaging.delivery`, letto come un'azienda vera."""
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    data["messaging"]["delivery"] = delivery(**kw)
    (tmp_path / f"{slug}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_tenant_config(slug, tmp_path)


def production(monkeypatch, *accounts):
    monkeypatch.setenv("SOLLECITO_AMBIENTE", "produzione")
    monkeypatch.setenv("MAIL_TRANSPORT", "brevo")
    for account in accounts:
        monkeypatch.setenv(f"{account}_SMTP_LOGIN", f"login-{account.lower()}@smtp-brevo.com")
        monkeypatch.setenv(f"{account}_SMTP_KEY", f"chiave-{account.lower()}")


class FakeSmtp:
    """Server SMTP di Brevo finto: registra connessioni e comandi; account sospesi."""

    connections: list = []
    suspended: set = set()

    def __init__(self, host, port, timeout=None):
        self.log = {"host": host, "port": port, "rcpt": []}
        FakeSmtp.connections.append(self.log)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.log["tls"] = context

    def login(self, user, key):
        if user in FakeSmtp.suspended:
            raise smtplib.SMTPAuthenticationError(535, b"account suspended")
        self.log["login"] = (user, key)

    def mail(self, sender):
        self.log["from"] = sender
        return 250, b"OK"

    def rcpt(self, address):
        self.log["rcpt"].append(address)
        return 250, b"OK"

    def data(self, data):
        self.log["data"] = data
        return 250, b"2.0.0 OK: queued as <brevo-123@smtp-relay.brevo.com>"


@pytest.fixture(autouse=True)
def fake_smtp(monkeypatch):
    FakeSmtp.connections, FakeSmtp.suspended = [], set()
    monkeypatch.setattr(BrevoSender, "smtp_factory", FakeSmtp)


def email(cfg, *to, cc=()) -> EmailMessage:
    e = EmailMessage()
    e["From"] = f"Lorvani <{cfg.messaging.from_address}>"
    e["To"] = ", ".join(to)
    if cc:
        e["Cc"] = ", ".join(cc)
    e["Subject"] = "Promemoria"
    e["Message-ID"] = "<sollecito-1@lorvani.example>"
    e.set_content("Testo")
    return e


# --- configurazione ----------------------------------------------------------------------


def test_predefinito_mailpit():
    cfg = load_tenant_config("lorvani")
    assert cfg.messaging.delivery.provider == "mailpit"
    assert isinstance(sender_for(cfg), SmtpSender)


def test_brevo_con_protezioni_approva_tutto(tmp_path):
    cfg = load(tmp_path)
    d = cfg.messaging.delivery
    assert (d.provider, d.account, d.safeguards) == ("brevo", "BREVO_LORVANI", True)
    assert cfg.dunning.approval_mode == "all"  # nel file è per_level
    assert all(lv.requires_approval for lv in cfg.dunning.escalation)


def test_protezioni_tolte_solo_esplicitamente(tmp_path):
    cfg = load(tmp_path, safeguards=False, allowlist=[])
    assert not cfg.messaging.delivery.guarded
    assert cfg.dunning.approval_mode == "per_level"


def test_protezioni_senza_lista_ammessa_rifiutate(tmp_path):
    with pytest.raises(ConfigError, match="allowlist"):
        load(tmp_path, allowlist=[])


def test_chiavi_mai_nel_file(tmp_path):
    with pytest.raises(ConfigError, match="account"):
        load(tmp_path, account="xsmtpsib-0123456789abcdef")
    with pytest.raises(ConfigError, match="chiavi non previste"):
        load(tmp_path, smtp_key="xsmtpsib-0123456789abcdef")


def test_servizio_reale_senza_data_di_partenza_rifiutato(tmp_path):
    with pytest.raises(ConfigError, match="live_from"):
        load(tmp_path, live_from=None)


# --- doppio consenso: file dell'azienda e .env della macchina ----------------------------


def test_nei_test_nessuna_chiave_e_nessun_servizio_reale(tmp_path):
    assert not any(k.startswith("BREVO_") for k in os.environ)
    assert "SOLLECITO_AMBIENTE" not in os.environ
    assert not getattr(sender_for(load(tmp_path)), "real", False)


@pytest.mark.parametrize("missing", ["SOLLECITO_AMBIENTE", "MAIL_TRANSPORT"])
def test_manca_un_consenso_resta_mailpit(tmp_path, monkeypatch, missing):
    cfg = load(tmp_path)
    production(monkeypatch, "BREVO_LORVANI")
    monkeypatch.delenv(missing)
    assert isinstance(sender_for(cfg), SmtpSender)


def test_database_della_demo_sempre_mailpit(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    production(monkeypatch, "BREVO_LORVANI")
    monkeypatch.setenv("SOLLECITO_DB", "demo")
    assert isinstance(sender_for(cfg), SmtpSender)


def test_produzione_senza_chiavi_si_ferma(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    production(monkeypatch)
    with pytest.raises(SendError, match="BREVO_LORVANI_SMTP_KEY"):
        sender_for(cfg)


def test_produzione_con_le_chiavi_dell_azienda(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    production(monkeypatch, "BREVO_LORVANI")
    s = sender_for(cfg)
    assert isinstance(s, BrevoSender) and s.login == "login-brevo_lorvani@smtp-brevo.com"
    assert FakeSmtp.connections == []  # creato, nessuna connessione


# --- trasporto Brevo ---------------------------------------------------------------------


def test_invio_con_brevo(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    production(monkeypatch, "BREVO_LORVANI")
    result = sender_for(cfg).send(email(cfg, "amm@rossi-impianti.it", cc=["giulia@lorvani.it"]))
    (conn,) = FakeSmtp.connections
    assert (conn["host"], conn["port"]) == ("smtp-relay.brevo.com", 587)
    assert verifies_with_certifi(conn["tls"])
    assert conn["login"] == ("login-brevo_lorvani@smtp-brevo.com", "chiave-brevo_lorvani")
    assert conn["from"] == cfg.messaging.from_address.lower()
    assert conn["rcpt"] == ["amm@rossi-impianti.it", "giulia@lorvani.it"]
    assert result.message_id == "<sollecito-1@lorvani.example>"
    assert "brevo-123" in result.provider_id


def verifies_with_certifi(context) -> bool:
    return (
        isinstance(context, ssl.SSLContext)
        and context.verify_mode == ssl.CERT_REQUIRED
        and context.check_hostname
        and context.cert_store_stats()["x509_ca"] > 0
    )


def test_certificati_da_certifi_anche_senza_quelli_del_sistema(tmp_path, monkeypatch):
    """Python senza elenco delle autorità (python.org senza «Install Certificates»)."""
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "manca.pem"))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "manca"))
    assert ssl.create_default_context().cert_store_stats()["x509_ca"] == 0  # il caso del 26/11
    assert verifies_with_certifi(transport.tls_context())


def test_domini_riservati_mai(tmp_path, monkeypatch):
    cfg = load(tmp_path, safeguards=False, allowlist=[])  # anche senza protezioni
    production(monkeypatch, "BREVO_LORVANI")
    s = sender_for(cfg)
    for address in ("amm@rossi.example", "x@cliente.test", "y@z.invalid", "a@example.com"):
        with pytest.raises(RecipientRefused, match="riservato"):
            s.send(email(cfg, address))
    assert FakeSmtp.connections == []
    s.send(email(cfg, "amm@rossi-impianti.it"))
    assert len(FakeSmtp.connections) == 1


def test_lista_ammessa_nel_primo_periodo(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    production(monkeypatch, "BREVO_LORVANI")
    s = sender_for(cfg)
    with pytest.raises(RecipientRefused, match="lista"):
        s.send(email(cfg, "amm@rossi-impianti.it", cc=["commerciale@altro.it"]))
    assert FakeSmtp.connections == []
    s.send(email(cfg, "chiunque@rossi-impianti.it", cc=["giulia@lorvani.it"]))


def test_mittente_di_un_altra_azienda_rifiutato(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    production(monkeypatch, "BREVO_LORVANI")
    e = email(cfg, "amm@rossi-impianti.it")
    e.replace_header("From", "altra@valbruna.it")
    with pytest.raises(SendError, match="mittente"):
        sender_for(cfg).send(e)


def test_mailpit_resta_solo_locale(monkeypatch):
    monkeypatch.setenv("MAIL_TRANSPORT", "brevo")
    monkeypatch.setenv("SMTP_HOST", "smtp-relay.brevo.com")
    with pytest.raises(SendError, match="non locale"):
        sender_from_env()


# --- dispatcher --------------------------------------------------------------------------


def setup_tenant(session, make, cfg, email_address, erp="C9001"):
    tenant = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, tenant)
    c = make.customer(tenant, erp_code=erp, country="IT", legal_name="Rossi Impianti S.r.l.")
    session.add(Contact(tenant_id=tenant.id, customer_id=c.id, role="administration",
                        email=email_address, is_primary=True))  # fmt: skip
    make.invoice(c, "1234.50", number="77/2026")
    session.flush()
    run_day(session, cfg, tenant, FIRST_DAY)
    generate(session, cfg, tenant)
    action = session.scalars(
        select(DunningAction).where(
            DunningAction.tenant_id == tenant.id, DunningAction.kind == ActionKind.MESSAGE
        )
    ).one()
    if action.status == ActionStatus.PENDING_APPROVAL:
        manual.approve(session, tenant, action, "Giulia", FIRST_DAY)
    return tenant, action, session.get(Message, action.message_id)


def test_dato_finto_in_produzione_non_parte(session, make, tmp_path, monkeypatch):
    cfg = load(tmp_path, safeguards=False, allowlist=[])
    production(monkeypatch, "BREVO_LORVANI")
    tenant, action, msg = setup_tenant(session, make, cfg, "amm@rossi.example")
    result = Outbox(session, cfg, tenant, sender_from_env()).dispatch(FIRST_DAY)
    assert result.skipped["destinatario non ammesso"] == 1 and not result.sent
    assert (msg.status, action.status) == (MessageStatus.DRAFT, ActionStatus.APPROVED)
    event = session.scalar(select(Event).where(Event.event_type == "dispatch_recipient_refused"))
    assert "riservato" in event.reason and event.entity_id == msg.id
    assert FakeSmtp.connections == []


def test_fuori_lista_fermato_poi_ammesso_parte(session, make, tmp_path, monkeypatch):
    cfg = load(tmp_path, allowlist=["giulia@lorvani.it"])
    production(monkeypatch, "BREVO_LORVANI")
    tenant, action, msg = setup_tenant(session, make, cfg, "amm@rossi-impianti.it")
    result = Outbox(session, cfg, tenant, sender_from_env()).dispatch(FIRST_DAY)
    assert result.skipped["destinatario non ammesso"] == 1
    cfg = load(tmp_path, allowlist=["giulia@lorvani.it", "@rossi-impianti.it"])
    result = Outbox(session, cfg, tenant, sender_from_env()).dispatch(FIRST_DAY)
    assert sum(result.sent.values()) == 1 and msg.status == MessageStatus.SENT
    assert "brevo-123" in msg.provider_message_id


def test_servizio_reale_rifiutato_sul_database_della_demo(session, tmp_path, monkeypatch):
    cfg = load(tmp_path)
    production(monkeypatch, "BREVO_LORVANI")
    monkeypatch.setattr("app.sending.dispatcher.demo_database", lambda s: True)
    tenant = sync_tenant(session, cfg)
    with pytest.raises(SendError, match="demo"):
        Outbox(session, cfg, tenant, sender_from_env())


# --- un account per azienda --------------------------------------------------------------


def test_account_sospeso_non_tocca_le_altre_aziende(session, make, tmp_path, monkeypatch):
    """Brevo sospende l'account di Lorvani (troppi reclami): la seconda azienda invia
    con il suo account; e sospendere gli invii di Lorvani non ferma l'altra."""
    lorvani = load(tmp_path)
    other = replace(load(tmp_path, slug="seconda"), vat_number="01234567897",
                    legal_name="Seconda S.p.A.")  # fmt: skip
    assert other.messaging.delivery.account == "BREVO_SECONDA"
    production(monkeypatch, "BREVO_LORVANI", "BREVO_SECONDA")
    FakeSmtp.suspended = {os.environ["BREVO_LORVANI_SMTP_LOGIN"]}
    t1, _, msg1 = setup_tenant(session, make, lorvani, "amm@rossi-impianti.it")
    t2, _, msg2 = setup_tenant(session, make, other, "amm@rossi-impianti.it", erp="C9002")
    senders = sender_from_env()

    r1 = Outbox(session, lorvani, t1, senders).dispatch(FIRST_DAY)
    assert "account suspended" in r1.error and msg1.status == MessageStatus.DRAFT
    r2 = Outbox(session, other, t2, senders).dispatch(FIRST_DAY)
    assert sum(r2.sent.values()) == 1 and msg2.status == MessageStatus.SENT
    assert FakeSmtp.connections[-1]["login"][0] == os.environ["BREVO_SECONDA_SMTP_LOGIN"]

    pause_sending(session, t1, "Giulia", "reclami su Brevo", FIRST_DAY)
    assert "sospesi" in Outbox(session, lorvani, t1, senders).dispatch(FIRST_DAY).not_allowed
    assert Outbox(session, other, t2, senders).dispatch(FIRST_DAY).not_allowed is None


def test_reale_mai_senza_azienda():
    with pytest.raises(SendError, match="per azienda"):
        transport.TenantSenders().send(EmailMessage())


def test_riepilogo_di_valida(tmp_path):
    from app.config.check import first_month_end, summary, warnings

    text = summary(load(tmp_path))
    assert "invio: Brevo, account BREVO_LORVANI" in text
    assert "solo verso @rossi-impianti.it, giulia@lorvani.it" in text
    assert "su questa macchina: Mailpit" in text
    assert "tutto passa da una persona (protezioni del primo periodo)" in text
    assert any("primo mese" in w for w in warnings(load(tmp_path)))  # partito il 1/5/2026
    assert first_month_end(date(2027, 1, 31)) == date(2027, 2, 28)
