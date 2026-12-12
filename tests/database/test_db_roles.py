"""Utente del database dell'app (punto 4 della sicurezza): dati sì, struttura e registro no.

Si collega al database di test come `sollecito_app` (TEST_DATABASE_URL_APP in .env, creato da
scripts/db/ruolo_app.py); senza quell'URL i test si saltano.
"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.db import APP_ROLE, bind_tenant, database_url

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
    app_conn.execute(text("SELECT set_config('sollecito.tenant_id', :t, true)"), {"t": str(tenant)})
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


# --- isolamento per azienda (row level security) ---------------------------------------------

EXEMPT = {"users", "web_sessions"}  # servono a scoprire l'azienda di chi entra


def test_ogni_tabella_con_tenant_id_ha_l_isolamento(engine):
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT c.relname, c.relrowsecurity, c.relkind FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id'"
            " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v')"
        )).all()  # fmt: skip
        view = conn.execute(text(
            "SELECT reloptions FROM pg_class WHERE relname = 'v_installment_balance'"
        )).scalar_one()  # fmt: skip
    tables = {name: rls for name, rls, kind in rows if kind == "r"}
    assert len(tables) > 15
    assert {t for t, rls in tables.items() if not rls} == EXEMPT
    assert "security_invoker=true" in view  # la vista segue le regole di chi la legge


def _tenant(conn, slug: str) -> int:
    return conn.execute(text(
        "INSERT INTO tenants (slug, legal_name, vat_number) VALUES (:s, :s, :v) RETURNING id"
    ), {"s": slug, "v": str(abs(hash(slug)) % 10**11).zfill(11)}).scalar_one()  # fmt: skip


def _customer(session: Session, tenant_id: int, name: str) -> None:
    session.execute(text(
        "INSERT INTO customers (tenant_id, legal_name, vat_country, vat_number)"
        " VALUES (:t, :n, 'IT', '12345678901')"
    ), {"t": tenant_id, "n": name})  # fmt: skip


def _names(session: Session) -> set[str]:
    return set(session.scalars(text("SELECT legal_name FROM customers")))


def test_ogni_azienda_vede_e_scrive_solo_i_suoi_dati(app_conn):
    a, b = _tenant(app_conn, "rls-a"), _tenant(app_conn, "rls-b")
    session = Session(bind=app_conn, join_transaction_mode="create_savepoint")
    assert _names(session) == set()  # nessuna azienda: nessuna riga
    bind_tenant(session, a)
    _customer(session, a, "Cliente di A")
    session.commit()  # la sessione resta dell'azienda A anche dopo il commit
    assert _names(session) == {"Cliente di A"}
    bind_tenant(session, b)
    _customer(session, b, "Cliente di B")
    assert _names(session) == {"Cliente di B"}  # B non vede A
    with pytest.raises(ProgrammingError, match="row-level security"):
        with session.begin_nested():
            _customer(session, a, "Intruso")  # B non scrive a nome di A
    assert session.execute(text(
        "UPDATE customers SET legal_name = 'x' WHERE tenant_id = :a"), {"a": a}
    ).rowcount == 0  # fmt: skip
    session.close()


def test_l_azienda_si_ricorda_a_ogni_transazione(engine):
    """Fuori dai test: commit veri, ogni transazione nuova riceve di nuovo l'azienda."""
    app_engine = create_engine(APP_URL)
    with Session(app_engine) as s:
        tenant = _tenant(s.connection(), "rls-commit")
        s.commit()
        try:
            bind_tenant(s, tenant)
            _customer(s, tenant, "Cliente vero")
            s.commit()
            assert _names(s) == {"Cliente vero"}  # transazione nuova dopo il commit
            s.commit()
            with Session(app_engine) as other:  # un'altra sessione senza azienda
                assert _names(other) == set()
        finally:
            s.rollback()
            with engine.begin() as owner:  # il proprietario pulisce
                owner.execute(text("DELETE FROM customers WHERE tenant_id = :t"), {"t": tenant})
                owner.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": tenant})
    app_engine.dispose()


def test_l_app_aggiorna_le_statistiche_solo_con_la_funzione(app_conn):
    """L'utente dell'app non è proprietario: un ANALYZE diretto verrebbe saltato (solo un
    avviso). `sollecito_analyze()` lo fa per lui su un elenco fisso di tabelle; non può
    cambiarla né sostituirla."""
    app_conn.execute(text("SELECT sollecito_analyze()"))
    assert denied(app_conn, "CREATE OR REPLACE FUNCTION sollecito_analyze() RETURNS void "
                            "LANGUAGE sql AS 'SELECT 1'")  # fmt: skip
    assert denied(app_conn, "ALTER FUNCTION sollecito_analyze() SECURITY INVOKER")
