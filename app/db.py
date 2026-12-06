"""Connessione al database: URL letti da .env, mai scritti nel codice.

Due utenti del database (punto 4 della sicurezza):
- il proprietario (`DATABASE_URL`, `TEST_DATABASE_URL`, `DEMO_DATABASE_URL`): migrazioni, test
  e demo che rifanno il database da zero (`admin=True`);
- l'utente dell'app `sollecito_app` (stesse variabili con `_APP` in fondo): server, comandi e
  script. Legge e scrive i dati, ma non cambia la struttura, non tocca i trigger e nel registro
  `events` può solo aggiungere. In produzione è obbligatorio.
"""

import os
from functools import cache

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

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
    return create_engine(database_url(test))


def get_session(test: bool = False) -> Session:
    return sessionmaker(bind=get_engine(test))()
