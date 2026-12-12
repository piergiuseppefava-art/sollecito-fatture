"""Connessione al database: URL letti da .env, mai scritti nel codice.

Due utenti del database (punto 4 della sicurezza):
- il proprietario (`DATABASE_URL`, `TEST_DATABASE_URL`, `DEMO_DATABASE_URL`): migrazioni, test
  e demo che rifanno il database da zero (`admin=True`);
- l'utente dell'app `sollecito_app` (stesse variabili con `_APP` in fondo): server, comandi e
  script. Legge e scrive i dati, ma non cambia la struttura, non tocca i trigger e nel registro
  `events` può solo aggiungere. In produzione è obbligatorio.

Per l'utente dell'app il database mostra solo le righe di un'azienda (row level security):
quella che il codice gli comunica con `bind_tenant` appena sa di chi si tratta. Senza, non
vede nessuna riga delle tabelle con `tenant_id` (tranne utenti e sessioni dell'accesso, che
servono a scoprire l'azienda). Il proprietario non ha questo limite.
"""

import os
from functools import cache

from dotenv import load_dotenv
from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.orm import Session, SessionTransaction, sessionmaker

from app.secret_files import load_secret_files

# Ordine: variabili d'ambiente, file montati (/run/secrets: produzione), poi .env (sviluppo;
# nell'immagine non c'è, vedi .dockerignore). Nessuno dei due sovrascrive l'ambiente.
load_secret_files()
load_dotenv()


APP_ROLE = "sollecito_app"

# Permessi dell'utente dell'app; li dà il proprietario (migrazione 20261206 e
# scripts/db/ruolo_app.py), solo se l'utente esiste. Le tabelle nuove li ricevono dai
# privilegi predefiniti.
APP_ROLE_GRANTS = f"""
DO $$ BEGIN
IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
EXECUTE format('GRANT CONNECT ON DATABASE %I TO {APP_ROLE}', current_database());
GRANT USAGE ON SCHEMA public TO {APP_ROLE};
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {APP_ROLE};
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE};
REVOKE UPDATE, DELETE, TRUNCATE ON events FROM {APP_ROLE};
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON alembic_version FROM {APP_ROLE};
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {APP_ROLE};
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {APP_ROLE};
IF to_regprocedure('sollecito_analyze()') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION sollecito_analyze() TO {APP_ROLE};
END IF;
END IF;
END $$;
"""


def database_url(test: bool = False, admin: bool = False) -> str:
    """URL del database. SOLLECITO_DB=demo fa usare DEMO_DATABASE_URL (demo della Fase 8).

    Senza `admin` si usa l'utente dell'app (`..._APP`) se c'è; in produzione deve esserci.
    """
    if test:
        var = "TEST_DATABASE_URL"
    elif os.environ.get("SOLLECITO_DB", "main") == "demo":
        var = "DEMO_DATABASE_URL"
    else:
        var = "DATABASE_URL"
    if not admin:
        app_url = os.environ.get(f"{var}_APP")
        if app_url:
            return app_url
        if os.environ.get("SOLLECITO_AMBIENTE") == "produzione":
            raise RuntimeError(f"{var}_APP non impostata: in produzione l'app si collega "
                               f"come {APP_ROLE}, mai come proprietario del database")  # fmt: skip
    url = os.environ.get(var)
    if not url:
        raise RuntimeError(f"{var} non impostata: copia .env.example in .env")
    return url


@cache
def get_engine(test: bool = False) -> Engine:
    # Parametri nascosti negli errori: sono dati dei clienti, che non vanno nei log.
    return create_engine(database_url(test), hide_parameters=True)


def get_session(test: bool = False) -> Session:
    return sessionmaker(bind=get_engine(test))()


# --- azienda della sessione (row level security, migrazione 20261206_b) ------------------

TENANT_SETTING = "sollecito.tenant_id"
_SET_TENANT = text("SELECT set_config(:name, :value, true)")  # true: vale per la transazione


def refresh_statistics(session: Session) -> None:
    """ANALYZE delle tabelle scritte dalle importazioni (`sollecito_analyze()`, migrazione
    d7e1f3a9c204): vale anche per l'utente dell'app, che non è proprietario. Nella stessa
    transazione: le statistiche contano anche le righe appena scritte."""
    session.execute(text("SELECT sollecito_analyze()"))


def bind_tenant(session: Session, tenant_id: int) -> None:
    """Da qui in avanti la sessione lavora per questa azienda, anche dopo ogni commit."""
    session.info["tenant_id"] = int(tenant_id)
    if session.in_transaction():
        session.execute(_SET_TENANT, {"name": TENANT_SETTING, "value": str(int(tenant_id))})


@event.listens_for(Session, "after_begin")
def _tenant_on_begin(session: Session, transaction: SessionTransaction, conn: Connection) -> None:
    tenant_id = session.info.get("tenant_id")
    if tenant_id is not None:
        conn.execute(_SET_TENANT, {"name": TENANT_SETTING, "value": str(tenant_id)})
