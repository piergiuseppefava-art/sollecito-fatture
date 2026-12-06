"""Utente del database dell'app (punto 4 della sicurezza): dati sì, struttura e registro no.

Si collega al database di test come `sollecito_app` (TEST_DATABASE_URL_APP in .env, creato da
scripts/db/ruolo_app.py); senza quell'URL i test si saltano.
"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from app.db import APP_ROLE, database_url

APP_URL = os.environ.get("TEST_DATABASE_URL_APP")
pytestmark = pytest.mark.skipif(not APP_URL, reason="TEST_DATABASE_URL_APP non impostata")


@pytest.fixture
def app_conn(engine):  # `engine` del conftest: schema appena rifatto dalle migrazioni
    conn = create_engine(APP_URL).connect()
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def denied(conn, statement: str) -> bool:
    """Vero solo se PostgreSQL rifiuta per permessi (42501), non per un altro errore."""
    try:
        with conn.begin_nested():
            conn.execute(text(statement))
    except ProgrammingError as exc:
        if getattr(exc.orig, "sqlstate", None) == "42501":
            return True
        raise
    return False


def test_l_app_si_collega_come_utente_dell_app(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL_APP", APP_URL)
    assert database_url(test=True).startswith(APP_URL.split("@")[0].rsplit(":", 1)[0])
    assert APP_ROLE in database_url(test=True)
    assert APP_ROLE not in database_url(test=True, admin=True)


def test_in_produzione_serve_l_utente_dell_app(monkeypatch):
    monkeypatch.setenv("SOLLECITO_AMBIENTE", "produzione")
    monkeypatch.delenv("DATABASE_URL_APP", raising=False)
    monkeypatch.setenv("SOLLECITO_DB", "main")
    with pytest.raises(RuntimeError, match="DATABASE_URL_APP"):
        database_url()


def test_legge_e_scrive_i_dati(app_conn):
    tenant = app_conn.execute(text(
        "INSERT INTO tenants (slug, legal_name, vat_number)"
        " VALUES ('prova-ruolo', 'Prova', '00000000000') RETURNING id"
    )).scalar_one()  # fmt: skip
    app_conn.execute(text("UPDATE tenants SET legal_name = 'Prova 2' WHERE id = :t"), {"t": tenant})
    app_conn.execute(text(
        "INSERT INTO events (tenant_id, event_type, actor_type, actor)"
        " VALUES (:t, 'prova', 'system', 'test')"
    ), {"t": tenant})  # fmt: skip
    assert app_conn.execute(text("SELECT count(*) FROM events")).scalar_one() >= 1
    app_conn.execute(text("DELETE FROM tenants WHERE id = :t AND false"), {"t": tenant})


@pytest.mark.parametrize("statement", [
    "UPDATE events SET reason = 'x'",
    "DELETE FROM events",
    "TRUNCATE events",
    "ALTER TABLE events DISABLE TRIGGER trg_events_append_only",
    "DROP TABLE invoices",
    "CREATE TABLE prova (id int)",
    "UPDATE alembic_version SET version_num = 'x'",
])  # fmt: skip
def test_non_tocca_registro_ne_struttura(app_conn, statement):
    assert denied(app_conn, statement), statement
