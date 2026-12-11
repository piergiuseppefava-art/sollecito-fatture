"""I test non possono aprire il database principale né quello della demo (tests/conftest.py).

Un test che dimentica di sostituire una dipendenza (per esempio la classificazione in
sottofondo del webhook, che apre una sessione sua) deve fallire, non lavorare sui dati veri.
"""

import os

import pytest
from dotenv import load_dotenv

from app.db import database_url, get_session
from tests.conftest import PROTECTED_DATABASES, ROOT


@pytest.mark.parametrize("db", ["main", "demo"])
def test_principale_e_demo_non_raggiungibili(monkeypatch, db):
    monkeypatch.setenv("SOLLECITO_DB", db)
    load_dotenv(ROOT / ".env")  # come fanno alcuni comandi: non rimette gli indirizzi
    with pytest.raises(RuntimeError, match="non impostata"):
        database_url()
    with pytest.raises(RuntimeError, match="non impostata"):
        get_session()
    assert database_url(test=True, admin=True).split("/")[-1].endswith("_test")


def test_indirizzi_svuotati():
    assert all(os.environ[name] == "" for name in PROTECTED_DATABASES)
