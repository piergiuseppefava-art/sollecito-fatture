"""Un errore del database non arriva sullo schermo: contiene la query e i valori.

All'utente un testo generico, i dettagli nel log del server (`web/errors.py`). I nostri errori
(regole, dati mancanti) restano mostrati così come sono.
"""

import logging

from sqlalchemy.exc import IntegrityError

from tests.web.test_web_anomalies import client, log_in, tenant, toast  # noqa: F401
from web.errors import DB_ERROR, error_text
from web.views import dashboard as dashboard_view

QUERY = "INSERT INTO users (email, password_hash) VALUES (%(email)s, %(hash)s)"


def db_error() -> IntegrityError:
    return IntegrityError(QUERY, {"email": "x@y.example", "hash": "segreto"},
                          Exception("duplicate key value violates unique constraint"))  # fmt: skip


def test_testo_dell_errore():
    assert error_text(ValueError("serve una nota")) == "serve una nota"
    assert error_text(db_error()) == DB_ERROR


def test_azione_con_errore_del_database(client, session, tenant, monkeypatch, caplog):  # noqa: F811
    def broken(c):
        raise db_error()

    headers = log_in(client, session, tenant)
    monkeypatch.setattr(dashboard_view, "prepare", broken)
    # Le migrazioni all'avvio dei test (fileConfig di alembic) spengono i logger già creati.
    monkeypatch.setattr(logging.getLogger("web"), "disabled", False)
    with caplog.at_level(logging.ERROR, logger="web"):
        r = client.post("/azioni/prepara-solleciti", headers=headers)
    text, kind = toast(r)
    assert (text, kind) == (f"Non fatto: {DB_ERROR}", "err")
    assert "INSERT" not in r.text + str(r.headers) and "segreto" not in str(r.headers)
    assert "INSERT INTO users" in caplog.text  # i dettagli restano nel log del server
