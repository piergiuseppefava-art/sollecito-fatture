"""/health: il processo risponde. /ready: e il database è raggiungibile. Separati: con il
database giù il processo non va riavviato (non risolverebbe), va solo tolto dal traffico."""

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.api import main as api

client = TestClient(api.app, follow_redirects=False)


def test_pronto_con_il_database(engine, monkeypatch):
    monkeypatch.setattr(api, "ready_engine", lambda: engine)
    r = client.get("/ready")
    assert (r.status_code, r.json()) == (200, {"stato": "pronto"})


def test_database_giu_ready_503_health_200(monkeypatch):
    down = create_engine("postgresql+psycopg://nessuno:segreta@127.0.0.1:1/nessuno",
                         connect_args={"connect_timeout": 1})  # fmt: skip
    monkeypatch.setattr(api, "ready_engine", lambda: down)
    r = client.get("/ready")
    assert r.status_code == 503
    assert r.json() == {"stato": "database non raggiungibile"}  # nessun dettaglio dell'errore
    assert "segreta" not in r.text and "127.0.0.1" not in r.text
    assert client.get("/health").json() == {"stato": "ok"}


def test_senza_accesso_e_senza_azienda(engine, monkeypatch):
    """Lo chiamano Docker e lo script di rilascio: nessun login, nessuna sessione."""
    monkeypatch.setattr(api, "ready_engine", lambda: engine)
    r = TestClient(api.app, follow_redirects=False).get("/ready")
    assert r.status_code == 200 and "set-cookie" not in r.headers


def test_motore_di_ready_con_timeout_breve(monkeypatch):
    api.ready_engine.cache_clear()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db.example:5432/x")
    monkeypatch.delenv("DATABASE_URL_APP", raising=False)
    try:
        eng = api.ready_engine()
        assert api.READY_ARGS == {"connect_timeout": 2}
        assert eng.hide_parameters and eng.url.host == "db.example"
    finally:
        api.ready_engine.cache_clear()
