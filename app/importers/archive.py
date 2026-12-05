"""Copia dei file importati, per riaprire il documento originale (es. l'XML di una fattura).

Il database tiene solo nome e impronta SHA-256 del file; qui la copia, con l'impronta come nome:
`data/archivio/<azienda>/<sha256><estensione>` (fuori da git; `SOLLECITO_ARCHIVIO` per un'altra
cartella, i test usano una cartella temporanea). Si salva anche quando il file era già
importato, così un'importazione ripetuta riempie l'archivio delle importazioni vecchie.
"""

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_SUFFIX = re.compile(r"^(\.[A-Za-z0-9]{1,8}){0,2}$")


def folder(slug: str) -> Path:
    base = os.environ.get("SOLLECITO_ARCHIVIO") or ROOT / "data" / "archivio"
    return Path(base) / slug


def _suffix(name: str) -> str:
    """«IT01_001.xml.p7m» → «.xml.p7m»; niente di strano nel nome del file salvato."""
    parts = Path(name).suffixes[-2:]
    suffix = "".join(parts).lower()
    return suffix if _SUFFIX.match(suffix) else ""


def store(slug: str, digest: str, name: str, data: bytes) -> Path:
    if not _DIGEST.match(digest):
        raise ValueError("impronta non valida")
    target = folder(slug) / f"{digest}{_suffix(name)}"
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    return target


def find(slug: str, digest: str) -> Path | None:
    if not _DIGEST.match(digest):
        return None
    for path in sorted(folder(slug).glob(f"{digest}*")):
        if not path.name.endswith(".tmp"):
            return path
    return None
