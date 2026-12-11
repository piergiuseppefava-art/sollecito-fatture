"""Configurazione dell'azienda: una sola versione per interfaccia e webhook, senza riavvii.

`load_tenant_config` rilegge il file solo se è cambiato (data di modifica e dimensione):
prima l'interfaccia lo rileggeva a ogni richiesta e il webhook lo teneva per sempre, così
dopo una modifica i due vedevano configurazioni diverse fino al riavvio.
"""

import logging
import os
import shutil

import pytest

from app.config import CONFIG_DIR, ConfigError, load_tenant_config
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
