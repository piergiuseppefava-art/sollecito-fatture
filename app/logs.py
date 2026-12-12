"""Log dell'applicazione: JSON in produzione (`SOLLECITO_LOG=json`), testo in sviluppo.

Mai dati personali nei log (docs/GDPR.md, sezione «Log»): niente indirizzi email, testi
delle risposte, IBAN. La regola è non passarli mai ai log; in più, come rete di sicurezza,
email e IBAN si coprono anche nei messaggi e nelle eccezioni (`[email]`, `[iban]`). I testi
liberi non si possono riconoscere: per questo non si scrivono mai, nemmeno nei messaggi
delle eccezioni del nostro codice. Dei campi aggiunti con `extra=` passano solo quelli
dell'elenco `FIELDS`; delle richieste web solo metodo, percorso senza query string (che
contiene ricerche e il token del webhook), esito e durata: niente IP né browser.
"""

import json
import logging
import os
import re
import sys
from datetime import UTC, datetime
from typing import TextIO

OURS = ("app", "web", "scripts", "uvicorn")
FIELDS = ("azienda", "passo", "conteggi", "ms", "metodo", "percorso", "stato", "esito")

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# IBAN: paese, controllo, 11-30 caratteri, anche a gruppi di 4 separati da spazi.
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}\b")


def redact(text: str) -> str:
    return IBAN_RE.sub("[iban]", EMAIL_RE.sub("[email]", text))


class _Redacting(logging.Formatter):
    def message(self, record: logging.LogRecord) -> str:
        return redact(record.getMessage())

    def exception(self, record: logging.LogRecord) -> str | None:
        if not record.exc_info:
            return None
        return redact(self.formatException(record.exc_info))


class JsonFormatter(_Redacting):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ora": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "livello": record.levelname,
            "modulo": record.name,
            "messaggio": self.message(record),
        }
        data |= {k: getattr(record, k) for k in FIELDS if hasattr(record, k)}
        if (exc := self.exception(record)) is not None:
            data["eccezione"] = exc
        return json.dumps(data, ensure_ascii=False, default=str)


class TextFormatter(_Redacting):
    def format(self, record: logging.LogRecord) -> str:
        text = f"{record.levelname} {record.name}: {self.message(record)}"
        if (exc := self.exception(record)) is not None:
            text += "\n" + exc
        return text


def wants_json() -> bool:
    return os.environ.get("SOLLECITO_LOG", "").lower() == "json"


def setup(stream: TextIO | None = None, as_json: bool | None = None) -> logging.Handler:
    """Un gestore sul logger principale (sostituisce quello messo da una chiamata
    precedente); i log di uvicorn passano di qui, quello degli accessi è spento (lo
    sostituisce il middleware di `app.api.main`). Restituisce il gestore."""
    root = logging.getLogger()
    for old in [h for h in root.handlers if getattr(h, "sollecito", False)]:
        root.removeHandler(old)
    handler = logging.StreamHandler(stream or sys.stderr)
    # segno nostro sul gestore, per riconoscerlo e toglierlo al prossimo setup()
    handler.sollecito = True  # type: ignore[attr-defined]  # attributo aggiunto da noi
    handler.setFormatter(JsonFormatter() if (wants_json() if as_json is None else as_json)
                         else TextFormatter())  # fmt: skip
    root.addHandler(handler)
    # Le librerie esterne solo da WARNING: a INFO scrivono gli URL interi (httpx: «HTTP
    # Request: POST ...?token=...»). INFO solo per il nostro codice e per l'avvio di uvicorn.
    root.setLevel(logging.WARNING)
    for name in OURS:
        logging.getLogger(name).setLevel(logging.INFO)
    for name in ("uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    return handler


def teardown(handler: logging.Handler) -> None:
    logging.getLogger().removeHandler(handler)
