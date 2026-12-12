"""Segreti solo da variabili d'ambiente o da file montati (/run/secrets), mai nell'immagine."""

import os
from pathlib import Path

import pytest

from app import secret_files as secrets

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "ANTHROPIC_API_KEY").write_text("sk-prova-123\n")
    (tmp_path / "DATABASE_URL_APP").write_text("postgresql+psycopg://app:pw@db/sollecito")
    (tmp_path / "minuscolo").write_text("ignorato")
    (tmp_path / "VUOTO").write_text("\n")
    (tmp_path / "CARTELLA").mkdir()
    return tmp_path


def test_file_montati_diventano_variabili_del_processo(folder, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "DATABASE_URL_APP", "VUOTO", "CARTELLA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SOLLECITO_SEGRETI", str(folder))
    loaded = secrets.load_secret_files()
    assert loaded == ["ANTHROPIC_API_KEY", "DATABASE_URL_APP"]  # solo i nomi, mai i valori
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-prova-123"
    assert os.environ["DATABASE_URL_APP"].endswith("@db/sollecito")
    assert "minuscolo" not in os.environ and "VUOTO" not in os.environ


def test_la_variabile_d_ambiente_vince_sul_file(folder, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dall-ambiente")
    monkeypatch.delenv("DATABASE_URL_APP", raising=False)
    monkeypatch.setenv("SOLLECITO_SEGRETI", str(folder))
    assert secrets.load_secret_files() == ["DATABASE_URL_APP"]
    assert os.environ["ANTHROPIC_API_KEY"] == "dall-ambiente"


def test_senza_cartella_non_succede_nulla(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLLECITO_SEGRETI", str(tmp_path / "non-esiste"))
    assert secrets.load_secret_files() == []


def test_cartella_predefinita_quella_di_docker(monkeypatch):
    monkeypatch.delenv("SOLLECITO_SEGRETI", raising=False)
    assert secrets.secrets_dir() == Path("/run/secrets")


def test_caricati_prima_del_file_env():
    """L'ordine: ambiente, poi file montati, poi .env (che nel container non c'è)."""
    source = (ROOT / "app" / "db.py").read_text(encoding="utf-8")
    assert source.index("load_secret_files()") < source.index("load_dotenv()")


def test_nell_immagine_niente_segreti_ne_dati():
    patterns = {line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()
                if line.strip() and not line.startswith("#")}  # fmt: skip
    for required in (".env", ".env.*", "data/", "config/tenants/", ".git/", ".venv/"):
        assert required in patterns, required
    assert "!.env.example" not in patterns  # nemmeno l'esempio: l'immagine non legge .env
