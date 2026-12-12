"""Ripristino di un backup su un database vuoto, e verifica del risultato.

    uv run python -m scripts.ops.ripristina CARTELLA_DEL_BACKUP --verso URL [--file DIR]
    uv run python -m scripts.ops.ripristina CARTELLA_DEL_BACKUP --verso URL --solo-verifica

`--verso`: il database di destinazione, come proprietario (la password meglio in PGPASSWORD
che nell'URL). Deve essere vuoto: il ripristino non sovrascrive mai. `--file`: dove rimettere
i file (cartelle `archivio`, `uploads`, `config-tenants`, che devono essere vuote o assenti;
predefinito: una cartella nuova accanto al backup).

Prima di ripristinare controlla le impronte del backup; dopo, verifica che:
- la revisione delle migrazioni sia quella del backup (e avvisa se il codice è più avanti:
  allora `alembic upgrade head`);
- le righe di ogni tabella, per azienda, siano quelle del manifest;
- la row level security sia attiva sulle stesse tabelle, l'utente dell'app abbia i suoi
  permessi e ci sia `sollecito_analyze()`;
- i file rimessi abbiano le impronte del manifest.
Esce con 1 e l'elenco delle differenze se qualcosa non torna.
"""

import argparse
import json
import sys
import tarfile
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from app import logs
from app.db import APP_ROLE
from scripts.ops.common import (
    DUMP,
    FILES,
    MANIFEST,
    ROOT,
    OpsError,
    file_hashes,
    rls_tables,
    row_counts,
    run,
    sha256,
    tool,
)

FOLDERS = ("archivio", "uploads", "config-tenants")


def read_manifest(folder: Path) -> dict:
    path = folder / MANIFEST
    if not path.is_file():
        raise OpsError(f"{path}: manca il manifest (backup incompleto?)")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for name, expected in manifest["impronte"].items():
        if not (folder / name).is_file() or sha256(folder / name) != expected:
            raise OpsError(f"{folder / name}: impronta diversa dal manifest (file rovinato)")
    return manifest


def code_head() -> str:
    return ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_current_head()


def restore(folder: Path, target_url: str, files_dest: Path) -> list[str]:
    """Ripristina e verifica; restituisce le differenze (vuoto: tutto come nel backup)."""
    manifest = read_manifest(folder)
    for name in FOLDERS:
        existing = files_dest / name
        if existing.exists() and any(existing.iterdir()):
            raise OpsError(f"{existing}: non è vuota, il ripristino non sovrascrive")
    engine = create_engine(target_url, hide_parameters=True)
    try:
        with engine.connect() as conn:
            tables = conn.scalar(text(
                "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"))  # fmt: skip
            if tables:
                raise OpsError("il database di destinazione non è vuoto: il ripristino non "
                               "sovrascrive mai")  # fmt: skip
            if not conn.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :r"),
                               {"r": APP_ROLE}):  # fmt: skip
                try:
                    conn.execute(text(f"CREATE ROLE {APP_ROLE} NOLOGIN"))
                    conn.commit()
                except ProgrammingError as exc:
                    raise OpsError(f"manca l'utente {APP_ROLE} e non si può crearlo: crearlo "
                                   "con `python -m scripts.db.ruolo_app`") from exc  # fmt: skip
    finally:
        engine.dispose()
    run([tool("pg_restore"), "--exit-on-error", "--single-transaction", "--no-owner",
         "--no-password", f"--dbname={_libpq(target_url)}", str(folder / DUMP)],
        target_url)  # fmt: skip
    files_dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(folder / FILES, "r:gz") as tar:
        tar.extractall(files_dest, filter="data")  # niente percorsi fuori dalla cartella
    return verify(manifest, target_url, files_dest)


def _libpq(url: str) -> str:
    """Solo il nome del database: host, utente e password arrivano dall'ambiente."""
    from sqlalchemy.engine import make_url

    return make_url(url).database or ""


def verify(manifest: dict, target_url: str, files_dest: Path) -> list[str]:
    problems = []
    engine = create_engine(target_url, hide_parameters=True)
    try:
        with engine.connect() as conn:
            revision = conn.scalar(text("SELECT version_num FROM alembic_version"))
            if revision != manifest["revisione"]:
                problems.append(f"revisione {revision}, nel backup {manifest['revisione']}")
            counts = row_counts(conn)
            for table in sorted(set(counts) | set(manifest["righe"])):
                if counts.get(table) != manifest["righe"].get(table):
                    problems.append(f"righe di {table}: {counts.get(table)}, nel backup "
                                    f"{manifest['righe'].get(table)}")  # fmt: skip
            if rls_tables(conn) != manifest["row_level_security"]:
                problems.append("row level security non attiva sulle stesse tabelle")
            if not conn.scalar(
                text("SELECT prosecdef FROM pg_proc WHERE proname = 'sollecito_analyze'")
            ):
                problems.append("manca la funzione sollecito_analyze() (SECURITY DEFINER)")
            if not conn.scalar(text("SELECT has_table_privilege(:r, 'invoices', 'SELECT')"),
                               {"r": APP_ROLE}):  # fmt: skip
                problems.append(f"l'utente {APP_ROLE} non ha i suoi permessi")
    finally:
        engine.dispose()
    restored = file_hashes({name: files_dest / name for name in FOLDERS})
    for path in sorted(set(restored) | set(manifest["file"])):
        if restored.get(path) != manifest["file"].get(path):
            problems.append(f"file {path}: diverso o mancante")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ripristino di un backup, con verifica")
    parser.add_argument("cartella", type=Path)
    parser.add_argument("--verso", required=True, help="URL del database vuoto (proprietario)")
    parser.add_argument("--file", type=Path, default=None, help="dove rimettere i file")
    parser.add_argument(
        "--solo-verifica",
        action="store_true",
        help="non ripristina: confronta il database e i file con il backup",
    )
    args = parser.parse_args(argv)
    logs.setup()
    dest = args.file or args.cartella.with_name(args.cartella.name + "-file")
    try:
        if args.solo_verifica:
            problems = verify(read_manifest(args.cartella), args.verso, dest)
        else:
            problems = restore(args.cartella, args.verso, dest)
    except OpsError as exc:
        print(f"Ripristino non riuscito: {exc}", file=sys.stderr)
        return 1
    if problems:
        print("Il ripristino NON corrisponde al backup:\n  " + "\n  ".join(problems))
        return 1
    head = code_head()
    print(f"Ripristino verificato: database e file come nel backup; file in {dest}")
    if head != read_manifest(args.cartella)["revisione"]:
        print(f"Il codice è alla revisione {head}: lanciare `alembic upgrade head`")
    return 0


if __name__ == "__main__":
    sys.exit(main())
