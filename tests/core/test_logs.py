"""Log JSON senza dati personali: niente email, testi delle risposte, IBAN (docs/GDPR.md)."""

import io
import json
import logging

import pytest
from fastapi.testclient import TestClient

from app import logs
from app.api import main as api  # importato prima: configura i log all'avvio

IBAN = "IT60X0542811101000000123456"


@pytest.fixture
def captured():
    stream = io.StringIO()
    handler = logs.setup(stream=stream, as_json=True)
    try:
        yield stream
    finally:
        logs.teardown(handler)


def records(stream) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_una_riga_json_per_messaggio_con_i_campi_ammessi(captured):
    logging.getLogger("app.prova").info("passo fatto", extra={
        "azienda": "lorvani", "passo": "Invio", "conteggi": {"inviati": 3}, "ms": 12,
        "email": "amm@rossi.example"})  # fmt: skip
    (r,) = records(captured)
    assert r["livello"] == "INFO" and r["modulo"] == "app.prova"
    assert r["messaggio"] == "passo fatto"
    assert (r["azienda"], r["passo"], r["conteggi"], r["ms"]) == ("lorvani", "Invio",
                                                                 {"inviati": 3}, 12)  # fmt: skip
    assert "email" not in r  # solo i campi dell'elenco
    assert r["ora"].endswith("+00:00")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("scritto da Mario.Rossi@Example.IT oggi", "scritto da [email] oggi"),
        (f"accredito su {IBAN}", "accredito su [iban]"),
        ("accredito su IT60 X054 2811 1010 0000 0123 456", "accredito su [iban]"),
        ("DE89370400440532013000 e FR1420041010050500013M02606", "[iban] e [iban]"),
        ("fattura 91/2026 di 1.234,50 € scaduta da 10 giorni", None),
    ],
)
def test_email_e_iban_coperti(text, expected):
    assert logs.redact(text) == (text if expected is None else expected)


def test_coperti_anche_negli_argomenti_e_nelle_eccezioni(captured):
    log = logging.getLogger("app.prova")
    log.warning("contatto %s non valido", "amm@rossi.example")
    try:
        raise ValueError(f"Key (email)=(amm@rossi.example) already exists; iban {IBAN}")
    except ValueError:
        log.exception("salvataggio non riuscito")
    text = captured.getvalue()
    assert "rossi.example" not in text and IBAN not in text
    first, second = records(captured)
    assert first["messaggio"] == "contatto [email] non valido"
    assert "ValueError: Key (email)=([email]) already exists; iban [iban]" in second["eccezione"]


def test_parametri_sql_nascosti_negli_errori():
    from app.db import get_engine

    assert get_engine(test=True).hide_parameters is True


def test_log_degli_accessi_di_uvicorn_spento(captured):
    assert logging.getLogger("uvicorn.access").disabled
    assert logging.getLogger("uvicorn.error").propagate


def test_richieste_senza_query_string_ne_ip(session, captured):  # prima le migrazioni
    def test_db():
        yield session

    api.app.dependency_overrides[api.db] = test_db
    client = TestClient(api.app, follow_redirects=False)
    client.post("/webhooks/inbound?q=amm%40rossi.example&token=SEGRETO",
                headers={"User-Agent": "Prova/1"})  # fmt: skip
    client.get("/health")  # i controlli continui non si registrano
    (r,) = [x for x in records(captured) if x.get("percorso")]
    assert (r["metodo"], r["percorso"]) == ("POST", "/webhooks/inbound")
    api.app.dependency_overrides.clear()
    assert r["stato"] in (401, 403, 422, 503)  # rifiutata: conta solo che sia registrata
    assert isinstance(r["ms"], int)
    text = captured.getvalue()
    assert "HTTP Request" not in text  # httpx a INFO scrive l'URL con la query string
    assert "SEGRETO" not in text and "rossi" not in text and "testclient" not in text
    assert "Prova/1" not in text


def test_in_sviluppo_testo_leggibile_ma_coperto():
    stream = io.StringIO()
    handler = logs.setup(stream=stream, as_json=False)
    try:
        logging.getLogger("app.prova").warning("da %s", "amm@rossi.example")
    finally:
        logs.teardown(handler)
    assert stream.getvalue() == "WARNING app.prova: da [email]\n"


def test_formato_scelto_dall_ambiente(monkeypatch):
    monkeypatch.setenv("SOLLECITO_LOG", "json")
    assert logs.wants_json()
    monkeypatch.delenv("SOLLECITO_LOG")
    assert not logs.wants_json()
