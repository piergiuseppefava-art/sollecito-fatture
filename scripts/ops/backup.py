"""Backup: database (pg_dump) e file fuori dal database, con un manifest per la verifica.

    uv run python -m scripts.ops.backup [--cartella DIR] [--giorni 14]

Crea `<cartella>/AAAA-MM-GG-HHMMSS/` con `database.dump` (formato custom, tutto il database
come proprietario: anche registro e versione delle migrazioni), `file.tar.gz` (copie dei file
importati, caricamenti, configurazione delle aziende) e `manifest.json` (revisione delle
migrazioni, righe per tabella e per azienda, impronte). Dump e conteggi vengono dalla stessa
istantanea del database (`pg_export_snapshot`): coincidono anche se intanto arriva una
risposta. Si scrive in `...parziale` e si rinomina alla fine: un backup a metà non sembra
mai completo. Poi si tolgono i backup più vecchi di `--giorni` (predefinito 14,
`SOLLECITO_BACKUP_GIORNI`). Cartella: `SOLLECITO_BACKUP_DIR` o `data/backup`.

Il ripristino (con verifica): `scripts/ops/ripristina.py`. Copia fuori sede cifrata: da fare
prima dei dati reali (README).
"""

import argparse
import json
import logging
import os
import re
import shutil
import sys
import tarfile
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, text

from app import clock, logs
from app.db import database_url
from scripts.ops.common import (
    DUMP,
    FILES,
    MANIFEST,
    ROOT,
    OpsError,
    default_sources,
    file_hashes,
    rls_tables,
    row_counts,
    run,
    sha256,
    tool,
    tool_version,
)

log = logging.getLogger(__name__)
NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-\d{6}$")


def backup(owner_url: str, base: Path, sources: dict[str, Path] | None = None,
           now: datetime | None = None) -> Path:  # fmt: skip
    """Un backup completo in una cartella nuova sotto `base`; restituisce la cartella."""
    sources = default_sources() if sources is None else sources
    name = f"{now or clock.now():%Y-%m-%d-%H%M%S}"
    final = base / name
    work = base / f"{name}.parziale"
    if final.exists() or work.exists():
        raise OpsError(f"{final} esiste già")
    work.mkdir(parents=True)
    try:
        engine = create_engine(owner_url, hide_parameters=True)
        try:
            with engine.connect() as conn:
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                snapshot = conn.scalar(text("SELECT pg_export_snapshot()"))
                revision = conn.scalar(text("SELECT version_num FROM alembic_version"))
                counts = row_counts(conn)
                rls = rls_tables(conn)
                # pg_dump legge la stessa istantanea finché questa transazione è aperta
                run([tool("pg_dump"), "--format=custom", "--no-password",
                     f"--snapshot={snapshot}", f"--file={work / DUMP}"], owner_url)  # fmt: skip
                conn.rollback()
        finally:
            engine.dispose()
        with tarfile.open(work / FILES, "w:gz") as tar:
            for arcname, folder in sorted(sources.items()):
                if folder.is_dir():
                    tar.add(folder, arcname=arcname)
        manifest = {
            "creato": (now or clock.now()).isoformat(timespec="seconds"),
            "revisione": revision,
            "pg_dump": tool_version("pg_dump"),
            "righe": counts,
            "row_level_security": rls,
            "impronte": {DUMP: sha256(work / DUMP), FILES: sha256(work / FILES)},
            "file": file_hashes(sources),
        }
        (work / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1,
                                                sort_keys=True) + "\n")  # fmt: skip
        work.rename(final)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return final


def prune(base: Path, keep_days: int, today: date) -> list[str]:
    """Toglie i backup (e i parziali) più vecchi di `keep_days` giorni; le altre cartelle
    non si toccano. Restituisce i nomi tolti."""
    limit = today - timedelta(days=keep_days)
    removed = []
    for path in sorted(base.iterdir()) if base.is_dir() else []:
        m = NAME_RE.match(path.name.removesuffix(".parziale"))
        if path.is_dir() and m and date.fromisoformat(m[1]) < limit:
            shutil.rmtree(path)
            removed.append(path.name)
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backup del database e dei file")
    parser.add_argument("--cartella", type=Path,
                        default=Path(os.environ.get("SOLLECITO_BACKUP_DIR")
                                     or ROOT / "data" / "backup"))  # fmt: skip
    parser.add_argument("--giorni", type=int,
                        default=int(os.environ.get("SOLLECITO_BACKUP_GIORNI", "14")))  # fmt: skip
    args = parser.parse_args(argv)
    logs.setup()
    try:
        folder = backup(database_url(admin=True), args.cartella)
    except OpsError as exc:
        log.error("backup non riuscito: %s", exc)
        print(f"Backup non riuscito: {exc}", file=sys.stderr)
        return 1
    removed = prune(args.cartella, args.giorni, clock.today())
    size = sum(p.stat().st_size for p in folder.iterdir())
    log.info("backup fatto", extra={"esito": folder.name,
                                    "conteggi": {"byte": size, "tolti": len(removed)}})  # fmt: skip
    print(f"Backup in {folder} ({size / 1e6:.1f} MB); tolti {len(removed)} backup vecchi")
    return 0


if __name__ == "__main__":
    sys.exit(main())
