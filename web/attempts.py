"""Accessi sbagliati: limiti condivisi da tutti i processi del server.

I tentativi stanno nel database (`login_attempts`), non nella memoria di un processo: con
più worker uvicorn contano insieme. A ogni nuovo errore si cancellano le righe più vecchie
di `KEEP`, quindi la tabella non cresce. Della chiave si salva solo l'impronta SHA-256.

Nessuna attesa dentro la richiesta (terrebbe occupato un thread del server, ed è proprio
quello che userebbe chi attacca): si risponde subito «riprova tra N secondi».
- per IP, blocco progressivo: dal 5° errore in 15 minuti, 30 secondi dall'ultimo errore, poi
  il doppio a ogni errore in più, fino a 15 minuti;
- per email, un ritardo e non un blocco: dal 5° errore, 5 secondi, poi il doppio, fino a un
  minuto. Chi conosce l'email di un utente non può chiuderlo fuori per un quarto d'ora.
"""

import hashlib
import math
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import LoginAttempt

WINDOW = timedelta(minutes=15)
KEEP = timedelta(hours=1)
FREE = 5  # errori senza conseguenze nella finestra
PAUSE = {"ip": (30, 15 * 60), "email": (5, 60)}  # (prima pausa, pausa massima) in secondi


def now() -> datetime:
    return datetime.now(UTC)


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def wait_seconds(db: Session, keys: list[str]) -> int:
    """Secondi da aspettare prima di poter riprovare (0: si può)."""
    at, worst = now(), 0
    for key in keys:
        count, last = db.execute(
            select(func.count(LoginAttempt.id), func.max(LoginAttempt.failed_at)).where(
                LoginAttempt.key_hash == _hash(key), LoginAttempt.failed_at > at - WINDOW
            )
        ).one()
        if count < FREE:
            continue
        first, most = PAUSE[key.partition(":")[0]]
        pause = min(most, first * 2 ** min(count - FREE, 10))
        left = (last + timedelta(seconds=pause) - at).total_seconds()
        worst = max(worst, math.ceil(left))
    return worst


def record_failure(db: Session, keys: list[str], tenant_id: int | None = None) -> None:
    at = now()
    db.execute(delete(LoginAttempt).where(LoginAttempt.failed_at < at - KEEP))
    for key in keys:
        db.add(LoginAttempt(tenant_id=tenant_id, key_hash=_hash(key), failed_at=at))
    db.flush()


def clear(db: Session, key: str) -> None:
    """Accesso riuscito: via gli errori di quella email (quelli dell'IP scadono da soli)."""
    db.execute(delete(LoginAttempt).where(LoginAttempt.key_hash == _hash(key)))


def message(seconds: int) -> str:
    if seconds < 120:
        when = "1 secondo" if seconds == 1 else f"{seconds} secondi"
    else:
        when = f"{math.ceil(seconds / 60)} minuti"
    return f"Troppi tentativi sbagliati. Riprova tra {when}."
