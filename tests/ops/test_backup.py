"""Backup e ripristino verificato, con pg_dump e pg_restore veri su database usa e getta."""

import json
import os
import shutil
from datetime import date, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from alembic import command
from app import clock
from app.config import load_tenant_config, sync_tenant
from app.importers import cli
from scripts.ops import backup as bk
from scripts.ops import ripristina as rp
from scripts.ops.common import DUMP, MANIFEST, OpsError
from tests.conftest import alembic_config

WHEN = datetime(2026, 12, 12, 2, 30, tzinfo=clock.ROME)


def admin_engine():
    """Chi può creare database: come scripts/db/ruolo_app (PG_ADMIN_URL in CI, in locale
    l'amministratore del Mac senza password)."""
    url = make_url(os.environ.get("PG_ADMIN_URL", "postgresql:///postgres"))
    return create_engine(url.set(drivername="postgresql+psycopg"), isolation_level="AUTOCOMMIT")


@pytest.fixture
def databases(test_url):
    """Due database nuovi (origine e destinazione), del proprietario dei test; tolti alla fine."""
    owner = make_url(test_url).username
    base = make_url(test_url).database
    names = [f"{base}_bk_origine", f"{base}_bk_destinazione"]
    admin = admin_engine()
    with admin.connect() as conn:
        for name in names:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{name}" OWNER "{owner}"'))
    urls = [make_url(test_url).set(database=n).render_as_string(hide_password=False)
            for n in names]  # fmt: skip
    try:
        yield urls
    finally:
        with admin.connect() as conn:
            for name in names:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def source(databases, small_dataset, tmp_path):
    """Origine con lo schema delle migrazioni e il dataset ridotto salvato davvero, più i
    file fuori dal database."""
    url = databases[0]
    command.upgrade(alembic_config(url), "head")
    engine = create_engine(url)
    with Session(engine) as session:
        cfg = load_tenant_config("lorvani")
        tenant = sync_tenant(session, cfg)
        cli.import_dataset(session, cfg, tenant, small_dataset)
        session.commit()
    engine.dispose()
    uploads = tmp_path / "uploads" / "lorvani"
    uploads.mkdir(parents=True)
    (uploads / "estratto.csv").write_text("data;importo\n2026-04-30;100,00\n")
    config = tmp_path / "config"
    config.mkdir()
    shutil.copy("config/tenants/lorvani.yaml", config / "lorvani.yaml")
    sources = {"archivio": Path(os.environ["SOLLECITO_ARCHIVIO"]),
               "uploads": tmp_path / "uploads", "config-tenants": config}  # fmt: skip
    assert any(sources["archivio"].rglob("*.xml"))  # le copie dei file importati
    return url, sources


def test_backup_e_ripristino_su_database_vuoto(source, databases, tmp_path):
    url, sources = source
    folder = bk.backup(url, tmp_path / "backup", sources, now=WHEN)
    assert folder.name == "2026-12-12-023000"
    manifest = json.loads((folder / MANIFEST).read_text())
    assert manifest["righe"]["invoices"] and manifest["righe"]["alembic_version"] == {"*": 1}
    assert "invoices" in manifest["row_level_security"]
    assert any(k.startswith("archivio/lorvani/") for k in manifest["file"])
    assert "uploads/lorvani/estratto.csv" in manifest["file"]
    dest = tmp_path / "ripristinati"
    assert rp.restore(folder, databases[1], dest) == []
    assert (dest / "uploads" / "lorvani" / "estratto.csv").read_text().startswith("data;")


def test_la_verifica_trova_righe_e_file_diversi(source, databases, tmp_path):
    url, sources = source
    folder = bk.backup(url, tmp_path / "backup", sources, now=WHEN)
    dest = tmp_path / "ripristinati"
    assert rp.restore(folder, databases[1], dest) == []
    engine = create_engine(databases[1])
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO tenants (slug, legal_name, vat_number) "
                          "VALUES ('intrusa', 'Intrusa', '00000000000')"))  # fmt: skip
    engine.dispose()
    (dest / "uploads" / "lorvani" / "estratto.csv").write_text("cambiato")
    manifest = rp.read_manifest(folder)
    problems = rp.verify(manifest, databases[1], dest)
    assert any(p.startswith("righe di tenants:") for p in problems)
    assert "file uploads/lorvani/estratto.csv: diverso o mancante" in problems
    # e il comando lo dice con l'uscita 1
    assert rp.main([str(folder), "--verso", databases[1], "--file", str(dest),
                    "--solo-verifica"]) == 1  # fmt: skip


def test_non_sovrascrive_mai_e_rifiuta_un_backup_rovinato(source, databases, tmp_path):
    url, sources = source
    folder = bk.backup(url, tmp_path / "backup", sources, now=WHEN)
    with pytest.raises(OpsError, match="non è vuoto"):
        rp.restore(folder, url, tmp_path / "altrove")  # l'origine ha già le tabelle
    broken = tmp_path / "rovinato"
    shutil.copytree(folder, broken)
    with (broken / DUMP).open("ab") as f:
        f.write(b"x")
    with pytest.raises(OpsError, match="impronta diversa"):
        rp.restore(broken, databases[1], tmp_path / "altrove2")
    with create_engine(databases[1]).connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM pg_tables "
                                "WHERE schemaname = 'public'")) == 0  # fmt: skip


def test_tiene_gli_ultimi_14_giorni(tmp_path):
    names = ["2026-11-27-023000", "2026-11-28-023000", "2026-12-11-023000",
             "2026-11-01-023000.parziale", "appunti"]  # fmt: skip
    for n in names:
        (tmp_path / n).mkdir()
    removed = bk.prune(tmp_path, 14, date(2026, 12, 12))
    assert removed == ["2026-11-01-023000.parziale", "2026-11-27-023000"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "2026-11-28-023000",
        "2026-12-11-023000",
        "appunti",
    ]


def test_backup_fallito_non_lascia_mezze_cartelle(tmp_path, monkeypatch):
    def broken(*args, **kw):
        raise OpsError("pg_dump non riuscito: prova")

    monkeypatch.setattr(bk, "create_engine", broken)
    with pytest.raises(OpsError):
        bk.backup("postgresql+psycopg://x@localhost/x", tmp_path, {}, now=WHEN)
    assert list(tmp_path.iterdir()) == []
