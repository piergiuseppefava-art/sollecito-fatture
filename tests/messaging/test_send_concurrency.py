"""Due invii nello stesso momento non spediscono due volte lo stesso sollecito.

Per esempio due operatori che premono «Invia» insieme, o il comando da terminale mentre
qualcuno preme il pulsante. Serve un database vero con i dati salvati e due connessioni:
la fixture `session` lavora in una sola transazione annullata alla fine, quindi qui i dati
si salvano davvero e alla fine si cancellano tutte le tabelle.
"""

import threading

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import sync_tenant
from app.models import Contact, Message, Tenant
from app.models.enums import MessageStatus
from app.sending.dispatcher import Outbox
from tests.conftest import Factory
from tests.messaging.test_sending import FIRST_DAY, FakeSender, cfg, ready  # noqa: F401


@pytest.fixture
def committed(engine):
    """Sessione che salva davvero; alla fine svuota il database di test."""
    session = Session(bind=engine)
    yield session
    session.close()
    with engine.begin() as conn:
        tables = conn.scalars(text(
            "SELECT quote_ident(tablename) FROM pg_tables"
            " WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
        )).all()  # fmt: skip
        # Il registro events non si svuota per costruzione: il proprietario sospende il
        # blocco solo qui, sul database di test.
        conn.execute(text("ALTER TABLE events DISABLE TRIGGER trg_events_no_truncate"))
        conn.execute(text(f"TRUNCATE {', '.join(tables)} CASCADE"))
        conn.execute(text("ALTER TABLE events ENABLE TRIGGER trg_events_no_truncate"))


class TogetherOutbox(Outbox):
    """Le due esecuzioni leggono le bozze prima che una delle due cominci a inviare."""

    barrier: threading.Barrier

    def candidates(self, only=None):
        rows = super().candidates(only)
        self.barrier.wait(timeout=10)
        return rows


def test_due_invii_insieme_un_solo_messaggio(engine, committed, cfg):  # noqa: F811
    make = Factory(committed)
    tenant = sync_tenant(committed, cfg)
    make.statements_up_to_date(cfg, tenant)
    customer = make.customer(tenant, legal_name="Rossi Impianti S.r.l.")
    committed.add(Contact(tenant_id=tenant.id, customer_id=customer.id, role="administration",
                          email="amm@rossi.example", is_primary=True))  # fmt: skip
    make.invoice(customer, "1234.50", number="77/2026")
    _, msg = ready(committed, cfg, tenant)
    committed.commit()
    tenant_id, msg_id = tenant.id, msg.id  # letti qui: la sessione non va usata dai thread

    sender = FakeSender()
    TogetherOutbox.barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def dispatch():
        with Session(bind=engine) as s:
            try:
                t = s.get(Tenant, tenant_id)
                TogetherOutbox(s, cfg, t, sender).dispatch(FIRST_DAY)
                s.commit()
            except BaseException as exc:  # nel thread: si controlla dopo
                errors.append(exc)

    threads = [threading.Thread(target=dispatch) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert not errors, errors
    assert len(sender.sent) == 1
    committed.expire_all()
    status = committed.scalar(select(Message.status).where(Message.id == msg_id))
    assert status == MessageStatus.SENT
