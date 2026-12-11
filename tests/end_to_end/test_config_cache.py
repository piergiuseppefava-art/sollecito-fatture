"""Configurazione dell'azienda: una sola versione per interfaccia e webhook, senza riavvii.

`load_tenant_config` rilegge il file solo se è cambiato (data di modifica e dimensione):
prima l'interfaccia lo rileggeva a ogni richiesta e il webhook lo teneva per sempre, così
dopo una modifica i due vedevano configurazioni diverse fino al riavvio.
"""

import logging
import os
import shutil

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api import main as api
from app.config import CONFIG_DIR, ConfigError, load_tenant_config, sync_tenant
from app.models import Message
from app.replies import inbound


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    shutil.copy(CONFIG_DIR / "lorvani.yaml", tmp_path / "lorvani.yaml")
    monkeypatch.setattr(inbound, "CONFIG_DIR", tmp_path)
    return tmp_path


def change(path, old: str, new: str) -> None:
    """Modifica il file e ne sposta avanti la data (come un salvataggio più tardi)."""
    stat = path.stat()
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))


def test_file_non_cambiato_non_si_rilegge(config_dir):
    assert load_tenant_config("lorvani", config_dir) is load_tenant_config("lorvani", config_dir)


def test_modifica_vista_subito_da_interfaccia_e_webhook(config_dir):
    path = config_dir / "lorvani.yaml"
    before = load_tenant_config("lorvani", config_dir).messaging.from_name
    assert [c.messaging.from_name for c in inbound._configs()] == [before]
    change(path, f'from_name: "{before}"', 'from_name: "Ufficio crediti"')
    assert load_tenant_config("lorvani", config_dir).messaging.from_name == "Ufficio crediti"
    assert [c.messaging.from_name for c in inbound._configs()] == ["Ufficio crediti"]


def test_modifica_non_valida_non_resta_la_vecchia(config_dir):
    path = config_dir / "lorvani.yaml"
    load_tenant_config("lorvani", config_dir)
    change(path, "messaging:", "messaggi_sbagliati:")
    with pytest.raises(ConfigError, match="lorvani.yaml"):
        load_tenant_config("lorvani", config_dir)


def test_un_file_non_valido_non_ferma_le_altre_aziende(config_dir, monkeypatch, caplog):
    (config_dir / "rotta.yaml").write_text("company: [non valida\n", encoding="utf-8")
    (config_dir / "vuota.yaml").write_text("company: {}\n", encoding="utf-8")
    # Le migrazioni all'avvio dei test (fileConfig di alembic) spengono i logger già creati.
    monkeypatch.setattr(inbound.log, "disabled", False)
    with caplog.at_level(logging.ERROR, logger=inbound.log.name):
        slugs = [c.slug for c in inbound._configs()]
    assert slugs == ["lorvani"]
    assert "rotta.yaml non valida" in caplog.text and "vuota.yaml non valida" in caplog.text


def post(session, to: str):
    api.app.dependency_overrides[api.db] = lambda: session
    api.app.dependency_overrides[api.forwarder] = lambda: None
    api.app.dependency_overrides[api.background_classifier] = lambda: None
    try:
        body = {"from": "amm@rossi.example", "to": [to], "subject": "Re: sollecito",
                "text": "Pagato.", "message_id": f"{to}@rossi.example"}  # fmt: skip
        return TestClient(api.app).post("/webhooks/inbound", json=body)
    finally:
        api.app.dependency_overrides.clear()


def test_con_un_file_non_valido_il_webhook_chiede_di_riprovare(config_dir, session):
    """L'email non è di nessuna azienda valida ma potrebbe essere di quella col file rotto:
    503, così il servizio di posta la rimanda invece di perderla. Niente salvato."""
    assert post(session, "x@risposte.altra.example").status_code == 200  # ignorata
    (config_dir / "rotta.yaml").write_text("company: [non valida\n", encoding="utf-8")
    r = post(session, "x@risposte.altra.example")
    assert r.status_code == 503 and r.headers["retry-after"] == "300"
    assert session.scalar(select(func.count(Message.id))) == 0
    # le email delle aziende valide continuano a passare (qui: azienda non nel database)
    r = post(session, "cliente-1-abc@risposte.lorvani.example")
    assert r.status_code == 200 and r.json()["outcome"] == "ignorata"


def test_mailpit_con_un_file_non_valido_continua_e_lascia_da_riprovare(config_dir, session,
                                                                       monkeypatch):  # fmt: skip
    """Il recupero da Mailpit non si ferma: l'email resta lì e si rilegge al giro dopo."""
    (config_dir / "rotta.yaml").write_text("company: [non valida\n", encoding="utf-8")
    summaries = [{"ID": "A1", "MessageID": "a@x.example",
                  "To": [{"Address": "x@risposte.altra.example"}]}]  # fmt: skip
    monkeypatch.setattr(inbound, "mailpit_list", lambda limit=200: summaries)
    results = inbound.sync_mailpit(session)
    assert [outcome for outcome, _ in results] == ["da_riprovare"]


def test_un_campo_mancante_non_ferma_la_risposta_per_l_azienda_valida(config_dir, session):
    """Prima un `iban` mancante in un altro file dava KeyError, e il webhook rispondeva 500
    per tutte le aziende. Ora quel file si salta e la risposta per Lorvani si salva."""
    sync_tenant(session, load_tenant_config("lorvani", config_dir))
    broken = (config_dir / "lorvani.yaml").read_text(encoding="utf-8")
    broken = broken.replace('    iban: "IT79J0351211102000483908741"\n', "", 1)
    (config_dir / "rotta.yaml").write_text(broken.replace("lorvani.example", "rotta.example"),
                                           encoding="utf-8")  # fmt: skip
    with pytest.raises(ConfigError, match="bank_accounts\\[0\\]\\.iban mancante"):
        load_tenant_config("rotta", config_dir)
    r = post(session, "cliente-1-abc@risposte.lorvani.example")
    assert r.status_code == 200 and r.json()["outcome"] == "salvata"
