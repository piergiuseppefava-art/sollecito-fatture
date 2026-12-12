"""Parti comuni di backup e ripristino: strumenti di PostgreSQL, conteggi, impronte."""

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

from sqlalchemy import Connection, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]
DUMP = "database.dump"
FILES = "file.tar.gz"
MANIFEST = "manifest.json"


class OpsError(Exception):
    """Errore da mostrare così com'è a chi amministra (niente traceback)."""


def libpq_env(url: str) -> dict[str, str]:
    """Le credenziali per pg_dump e pg_restore nell'ambiente del processo, non sulla riga di
    comando (che si vede con `ps`)."""
    u = make_url(url)
    env = dict(os.environ)
    for var, value in (("PGHOST", u.host), ("PGPORT", u.port), ("PGUSER", u.username),
                       ("PGPASSWORD", u.password), ("PGDATABASE", u.database)):  # fmt: skip
        if value is not None:
            env[var] = str(value)
    return env


def tool(name: str) -> str:
    """Percorso di pg_dump o pg_restore (`SOLLECITO_PG_BIN` per una cartella precisa)."""
    folder = os.environ.get("SOLLECITO_PG_BIN")
    path = str(Path(folder) / name) if folder else shutil.which(name)
    if not path or not Path(path).exists():
        raise OpsError(f"{name} non trovato: installare il client di PostgreSQL 17")
    return path


def run(args: list[str], url: str) -> None:
    done = subprocess.run(args, env=libpq_env(url), capture_output=True, text=True)
    if done.returncode != 0:
        raise OpsError(f"{Path(args[0]).name} non riuscito: {done.stderr.strip()[-2000:]}")


def tool_version(name: str) -> str:
    out = subprocess.run([tool(name), "--version"], capture_output=True, text=True).stdout
    return out.strip()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def file_hashes(sources: dict[str, Path]) -> dict[str, str]:
    """Impronta di ogni file sotto le cartelle indicate, con il nome della cartella davanti."""
    out = {}
    for name, folder in sorted(sources.items()):
        if not folder.is_dir():
            continue
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            out[f"{name}/{path.relative_to(folder).as_posix()}"] = sha256(path)
    return out


def row_counts(conn: Connection) -> dict[str, dict[str, int]]:
    """Righe di ogni tabella, per azienda dove c'è `tenant_id` (il proprietario le vede tutte:
    la row level security non vale per lui)."""
    tables = conn.scalars(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
    )
    with_tenant = set(conn.scalars(text(
        "SELECT table_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND column_name = 'tenant_id'")))  # fmt: skip
    out = {}
    for table in tables:
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", table):
            raise OpsError(f"nome di tabella inatteso: {table!r}")
        if table in with_tenant:
            rows = conn.execute(
                text(f"SELECT tenant_id::text, count(*) FROM {table} GROUP BY 1 ORDER BY 1")
            )  # noqa: S608
            out[table] = {tenant: n for tenant, n in rows}
        else:
            out[table] = {"*": conn.scalar(text(f"SELECT count(*) FROM {table}"))}  # noqa: S608
    return out


def rls_tables(conn: Connection) -> list[str]:
    return list(
        conn.scalars(
            text(
                "SELECT relname FROM pg_class JOIN pg_namespace n ON n.oid = relnamespace "
                "WHERE nspname = 'public' AND relkind = 'r' AND relrowsecurity ORDER BY relname"
            )
        )
    )


def default_sources() -> dict[str, Path]:
    """Cosa c'è fuori dal database: copie dei file importati, caricamenti, configurazione."""
    archive = os.environ.get("SOLLECITO_ARCHIVIO") or ROOT / "data" / "archivio"
    return {"archivio": Path(archive), "uploads": ROOT / "data" / "uploads",
            "config-tenants": ROOT / "config" / "tenants"}  # fmt: skip
