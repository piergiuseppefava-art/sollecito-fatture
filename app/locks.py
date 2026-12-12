"""Blocco esclusivo per azienda: una sola giornata (o un solo invio dal pulsante) alla volta.

`pg_try_advisory_lock(NAMESPACE, tenant_id)` su una connessione dedicata. È un blocco di
sessione: resta sulla connessione finché non si libera, anche quando la connessione torna
nel pool (il rollback non lo libera). Per questo `pg_advisory_unlock` sta in un `finally`;
se nemmeno quello riesce (connessione rotta), la connessione si butta e PostgreSQL libera
il blocco chiudendola. Variante `try`: chi trova il blocco preso rinuncia subito invece di
aspettare e rifare tutto dopo.

Non funziona dietro un pgbouncer in modalità transazione (docs/DEPLOY.md).
"""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, text

NAMESPACE = 731_001  # «giornata»: distingue questi blocchi da altri blocchi consultivi

_TRY = text("SELECT pg_try_advisory_lock(:ns, :id)")
_UNLOCK = text("SELECT pg_advisory_unlock(:ns, :id)")


@contextmanager
def tenant_lock(bind: Engine | Connection, tenant_id: int) -> Iterator[bool]:
    """True se il blocco è nostro fino all'uscita, False se lo tiene già qualcun altro.
    `bind`: l'engine (o una connessione: si usa il suo engine per aprirne una nuova)."""
    conn = bind.engine.connect()
    params = {"ns": NAMESPACE, "id": int(tenant_id)}
    got = False
    try:
        got = bool(conn.scalar(_TRY, params))
        conn.commit()  # niente transazione aperta per tutta la giornata
        yield got
    finally:
        try:
            if got:
                conn.execute(_UNLOCK, params)
                conn.commit()
        except Exception:
            conn.invalidate()  # chiusa davvero: PostgreSQL libera il blocco
            raise
        finally:
            conn.close()
