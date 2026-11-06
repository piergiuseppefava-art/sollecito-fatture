"""Connessione al database: URL letti da .env, mai scritti nel codice."""

import os
from functools import cache

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

load_dotenv()


def database_url(test: bool = False) -> str:
    """URL del database. SOLLECITO_DB=demo fa usare DEMO_DATABASE_URL (demo della Fase 8)."""
    if test:
        var = "TEST_DATABASE_URL"
    elif os.environ.get("SOLLECITO_DB", "main") == "demo":
        var = "DEMO_DATABASE_URL"
    else:
        var = "DATABASE_URL"
    url = os.environ.get(var)
    if not url:
        raise RuntimeError(f"{var} non impostata: copia .env.example in .env")
    return url


@cache
def get_engine(test: bool = False) -> Engine:
    return create_engine(database_url(test))


def get_session(test: bool = False) -> Session:
    return sessionmaker(bind=get_engine(test))()
