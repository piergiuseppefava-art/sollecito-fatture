"""Fixture comuni: database di test ricreato dalla migrazione, una transazione per test."""

import os
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from itertools import count
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.db import database_url
from app.models import (
    Allocation,
    BankTransaction,
    Customer,
    Event,
    Installment,
    Invoice,
    Tenant,
)
from app.models.enums import AllocationMethod, AllocationStatus, DueDateSource

ROOT = Path(__file__).resolve().parent.parent

# Durante i test nessun codice può aprire il database principale o quello della demo: i loro
# indirizzi (letti da .env con l'import di app.db) si svuotano, e load_dotenv non li rimette
# perché non sovrascrive le variabili già presenti. Resta solo TEST_DATABASE_URL (*_test).
PROTECTED_DATABASES = ("DATABASE_URL", "DATABASE_URL_APP", "DEMO_DATABASE_URL",
                       "DEMO_DATABASE_URL_APP")  # fmt: skip
for _name in PROTECTED_DATABASES:
    os.environ[_name] = ""


def alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_url"] = url
    return config


# Variabili che permettono l'invio di email vere: tolte a ogni test (vedi
# app/sending/transport.py). Le chiavi hanno un nome per azienda: BREVO_<SLUG>_...,
# SES_<SLUG>_...; anche le AWS_* (chiavi o profilo AWS della macchina).
SENDING_ENV = ("SOLLECITO_AMBIENTE", "MAIL_TRANSPORT", "SOLLECITO_DB")
SENDING_PREFIXES = ("BREVO_", "SES_", "AWS_")


@pytest.fixture(autouse=True)
def no_real_email(monkeypatch):
    for name in list(os.environ):
        if name in SENDING_ENV or name.startswith(SENDING_PREFIXES):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def fast_passwords(monkeypatch):
    """Impronte delle password con un costo basso: quello vero (N=2^17) costa un quarto di
    secondo e 128 MB per impronta (tests/web/test_web_passwords.py lo prova)."""
    from web import auth

    monkeypatch.setitem(auth.SCRYPT, "n", 2**12)


@pytest.fixture(autouse=True)
def office_hours(monkeypatch):
    """L'invio guarda l'ora di Roma (messaging.send_window): nei test è sempre mezzogiorno,
    così l'esito non dipende da quando girano. I test della finestra la cambiano."""
    from datetime import datetime, time

    from app import clock
    from app.sending import dispatcher

    monkeypatch.setattr(dispatcher, "current_time",
                        lambda: datetime.combine(clock.today(), time(12), clock.ROME))  # fmt: skip


@pytest.fixture(autouse=True)
def file_archive(monkeypatch, tmp_path_factory):
    """Le copie dei file importati in una cartella temporanea, mai in data/archivio."""
    monkeypatch.setenv("SOLLECITO_ARCHIVIO", str(tmp_path_factory.mktemp("archivio")))


@pytest.fixture(scope="session")
def test_url() -> str:
    url = database_url(test=True, admin=True)
    # Protezione: lo schema viene distrutto, quindi solo su un database *_test.
    assert make_url(url).database.endswith("_test"), "TEST_DATABASE_URL deve puntare a *_test"
    return url


@pytest.fixture(scope="session")
def engine(test_url: str) -> Iterator[Engine]:
    engine = create_engine(test_url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    command.upgrade(alembic_config(test_url), "head")
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    transaction.rollback()
    connection.close()


def assert_rejected(session: Session, action: Callable[[], object], match: str | None = None):
    """L'azione deve essere rifiutata dal database; la sessione resta utilizzabile."""
    with pytest.raises(IntegrityError, match=match):
        with session.begin_nested():
            action()
            session.flush()


_seq = count(1)


class Factory:
    """Crea righe minime valide; ogni metodo accetta override dei campi."""

    def __init__(self, session: Session):
        self.session = session

    def _add(self, obj):
        self.session.add(obj)
        self.session.flush()
        return obj

    def tenant(self, **kw) -> Tenant:
        n = next(_seq)
        fields = dict(slug=f"tenant-{n}", legal_name=f"Azienda {n}", vat_number=f"{n:011d}")
        return self._add(Tenant(**fields | kw))

    def customer(self, tenant: Tenant, **kw) -> Customer:
        n = next(_seq)
        fields = dict(
            tenant_id=tenant.id,
            legal_name=f"Cliente {n}",
            vat_country="IT",
            vat_number=f"{n:011d}",
        )
        return self._add(Customer(**fields | kw))

    def invoice(self, customer: Customer, *amounts: str, **kw) -> Invoice:
        """Fattura con una rata per ogni importo; totale = somma delle rate."""
        fields = dict(
            tenant_id=customer.tenant_id,
            customer_id=customer.id,
            document_type="TD01",
            number=f"{next(_seq)}/2026",
            issue_date=date(2026, 3, 15),
            total_amount=sum((Decimal(a) for a in amounts), Decimal("0")),
        )
        invoice = Invoice(**fields | kw)
        invoice.installments = [
            Installment(
                tenant_id=customer.tenant_id,
                seq=i,
                due_date=date(2026, 4, 30),
                due_date_source=DueDateSource.XML,
                amount=Decimal(a),
            )
            for i, a in enumerate(amounts, start=1)
        ]
        return self._add(invoice)

    def credit_note(self, customer: Customer, amount: str, **kw) -> Invoice:
        fields = dict(
            tenant_id=customer.tenant_id,
            customer_id=customer.id,
            document_type="TD04",
            number=f"NC{next(_seq)}/2026",
            issue_date=date(2026, 4, 10),
            total_amount=Decimal(amount),
        )
        return self._add(Invoice(**fields | kw))

    def payment(self, tenant: Tenant, amount: str, **kw) -> BankTransaction:
        fields = dict(
            tenant_id=tenant.id,
            account_iban="IT60X0542811101000000123456",
            booking_date=date(2026, 5, 4),
            amount=Decimal(amount),
            dedup_key=f"tx-{next(_seq)}",
        )
        return self._add(BankTransaction(**fields | kw))

    def allocation(
        self, installment: Installment, amount: str, *, confirmed: bool = True, **kw
    ) -> Allocation:
        fields = dict(
            tenant_id=installment.tenant_id,
            installment_id=installment.id,
            amount=Decimal(amount),
            method=AllocationMethod.MANUAL,
            status=AllocationStatus.CONFIRMED if confirmed else AllocationStatus.PROPOSED,
            confirmed_at=datetime.now(UTC) if confirmed else None,
            confirmed_by="test" if confirmed else None,
        )
        return self._add(Allocation(**fields | kw))

    def statements_up_to_date(self, cfg, tenant: Tenant, until: date = date(2099, 12, 31)):
        """Estratti conto di tutti i conti ricevuti fino a `until`. Per i test che non provano
        gli estratti: senza, il motore e l'invio restano fermi
        (tests/reconciliation/test_bank_data.py)."""
        for a in cfg.bank_accounts:
            self._add(
                Event(tenant_id=tenant.id, actor_type="system", actor="test",
                      event_type="bank_statement_covered",
                      payload={"conto": a.key, "iban": a.iban, "fino_al": until.isoformat(),
                               "origine": "test"})
            )  # fmt: skip


@pytest.fixture
def make(session: Session) -> Factory:
    return Factory(session)


@pytest.fixture(scope="session")
def small_dataset(tmp_path_factory) -> Path:
    """Dataset sintetico ridotto (6 mesi, 15 clienti), generato una volta per sessione."""
    from synthetic.generate import generate
    from synthetic.params import Params

    out = tmp_path_factory.mktemp("dataset") / "seed-11"
    generate(11, Params.small(), out)
    return out
