"""Segreti da file montati: in produzione i segreti arrivano solo da variabili d'ambiente o
da file montati nel container (i `secrets:` di Docker Compose, in `/run/secrets`), mai
dall'immagine. Ogni file si chiama come la variabile (`DATABASE_URL_APP`,
`ANTHROPIC_API_KEY`, ...) e contiene il valore.

All'avvio i file diventano variabili d'ambiente del solo processo: così li trovano anche le
librerie che leggono l'ambiente da sole (Anthropic, boto3). Una variabile già impostata vince
sul file. Scelta invece di `env_file`, i cui valori si leggono con `docker inspect`.
"""

import os
import re
from pathlib import Path

NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


def secrets_dir() -> Path:
    return Path(os.environ.get("SOLLECITO_SEGRETI") or "/run/secrets")


def load_secret_files() -> list[str]:
    """Carica i file della cartella dei segreti; restituisce i nomi (mai i valori)."""
    folder = secrets_dir()
    if not folder.is_dir():
        return []
    loaded = []
    for path in sorted(folder.iterdir()):
        if not (path.is_file() and NAME_RE.match(path.name)) or path.name in os.environ:
            continue
        value = path.read_text(encoding="utf-8").strip()
        if value:
            os.environ[path.name] = value
            loaded.append(path.name)
    return loaded
