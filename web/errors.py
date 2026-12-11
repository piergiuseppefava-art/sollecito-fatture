"""Cosa dire all'utente quando un'azione non riesce.

I nostri errori (dati mancanti, regole del sollecito, invio non riuscito) hanno già un testo
pensato per chi usa l'interfaccia e si mostrano così come sono. Un errore del database invece
contiene la query e i valori: va solo nel log del server, all'utente un testo generico.
"""

import logging

from sqlalchemy.exc import SQLAlchemyError

log = logging.getLogger("web")

DB_ERROR = "errore del database, riprova. Se si ripete, avvisa l'amministratore"


def error_text(exc: Exception) -> str:
    """Il motivo da mostrare all'utente per un'azione non riuscita."""
    if isinstance(exc, SQLAlchemyError):
        log.error("errore del database in un'azione dell'interfaccia", exc_info=exc)
        return DB_ERROR
    return str(exc)
