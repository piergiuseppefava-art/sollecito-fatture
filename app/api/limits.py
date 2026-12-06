"""Limite alla dimensione delle richieste (sicurezza, punto 8).

Senza limite chiunque, anche senza accesso, potrebbe mandare corpi enormi (per esempio alla
pagina di accesso) e riempire la memoria del server. Il limite vale per richiesta: 1 MB per
moduli e azioni, di più solo dove si caricano file o arrivano email. Lo stesso limite va
messo anche nel proxy HTTPS davanti al server (README, «In produzione»).
"""

from fastapi import HTTPException
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MB = 1024 * 1024
DEFAULT_LIMIT = 1 * MB
# Caricamenti: i file si controllano poi uno per uno (20 MB, 100 MB in tutto dopo gli zip).
LIMITS = {
    "/fatture/importa": 101 * MB,
    "/incassi/estratti": 101 * MB,
    "/webhooks/inbound": 40 * MB,  # un'email con allegati
}
TOO_LARGE = "Richiesta troppo grande."


def limit_for(path: str) -> int:
    return LIMITS.get(path.rstrip("/") or "/", DEFAULT_LIMIT)


class BodyLimit:
    """Rifiuta con 413 i corpi oltre il limite: subito se lo dichiarano (Content-Length),
    altrimenti appena lo superano mentre arrivano."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = limit_for(scope["path"])
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > limit):
            await PlainTextResponse(TOO_LARGE, status_code=413)(scope, receive, send)
            return
        seen = 0

        async def limited() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise HTTPException(status_code=413, detail=TOO_LARGE)
            return message

        await self.app(scope, limited, send)
