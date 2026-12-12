"""Server HTTP: interfaccia web (`web/`) e webhook di ricezione delle risposte (Fase 8).

uv run uvicorn app.api.main:app --port 8000      →  http://127.0.0.1:8000
mailpit --webhook-url http://127.0.0.1:8000/webhooks/inbound/mailpit

- POST /webhooks/inbound/mailpit: Mailpit avvisa che è arrivato un messaggio (riassunto
  JSON con "ID"); l'email completa si scarica dall'API locale di Mailpit.
- POST /webhooks/inbound: JSON già normalizzato (from, to, cc, subject, text, html,
  message_id, in_reply_to), per un servizio reale (Postmark, SES) più avanti; con i verdetti
  del servizio sul mittente (spf, dkim, dmarc e, facoltativi, dkim_domain, spf_domain): in
  produzione senza un mittente verificato la risposta non ha effetti automatici
  (app/replies/sender_auth.py). Se un file di configurazione non è valido e nessuna azienda
  corrisponde, risponde 503: il servizio di posta riprova invece di perdere la risposta.
Dopo la risposta al webhook, in sottofondo, le risposte nuove vengono classificate e le
azioni applicate (Fase 9), per le aziende con `replies.enabled`.
Se WEBHOOK_TOKEN è impostato in .env, va passato nell'intestazione X-Webhook-Token o come
?token=... (Mailpit lo mette nell'URL). In produzione (SOLLECITO_AMBIENTE=produzione) il server
non parte senza un token di almeno 32 caratteri, il token vale solo nell'intestazione, il
webhook di Mailpit non c'è e nemmeno la documentazione automatica dell'API (/docs).
Ogni richiesta ha un limite di dimensione (app/api/limits.py).
"""

import hmac
import logging
import os
import time
from collections.abc import Callable, Iterator
from functools import cache
from typing import Annotated, Any

from fastapi import BackgroundTasks, Body, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from app import logs
from app.api.limits import BodyLimit
from app.db import database_url, get_session
from app.replies.actions import classify_all
from app.replies.inbound import (
    InboundResult,
    email_from_json,
    ingest_raw,
    mailpit_raw,
    sync_mailpit,
)
from app.sending.transport import Sender, sender_from_env
from web import main as web
from web.context import working_day

MIN_TOKEN_CHARS = 32


def production() -> bool:
    return os.environ.get("SOLLECITO_AMBIENTE") == "produzione"


def check_production_settings() -> None:
    """In produzione il server non parte se i webhook resterebbero aperti a chiunque."""
    if production() and len(os.environ.get("WEBHOOK_TOKEN", "")) < MIN_TOKEN_CHARS:
        raise RuntimeError(f"In produzione serve WEBHOOK_TOKEN di almeno {MIN_TOKEN_CHARS} "
                           "caratteri (es. python -c 'import secrets; "
                           "print(secrets.token_urlsafe(32))')")  # fmt: skip


check_production_settings()
_docs = {} if not production() else {"docs_url": None, "redoc_url": None, "openapi_url": None}
app = FastAPI(title="Sollecito", version="0.1", **_docs)
app.add_middleware(BodyLimit)
log = logging.getLogger(__name__)
logs.setup()
QUIET = ("/static/", "/health", "/ready")  # controlli continui e file: solo rumore


@app.middleware("http")
async def access_log(request, call_next):
    """Una riga per richiesta: metodo, percorso senza query string, esito, durata. Niente
    IP, niente browser, niente parametri (ricerche, token del webhook)."""
    start = time.monotonic()
    response = await call_next(request)
    path = request.url.path
    if not path.startswith(QUIET):
        log.info("richiesta", extra={"metodo": request.method, "percorso": path,
                                     "stato": response.status_code,
                                     "ms": round((time.monotonic() - start) * 1000)})  # fmt: skip
    return response


def classify_new_replies(sender: Sender | None) -> None:
    """In sottofondo: classifica le risposte arrivate (sessione propria)."""
    session = get_session()
    try:
        classify_all(session, working_day(), sender)  # SOLLECITO_OGGI nella demo
        session.commit()
    except Exception:  # noqa: BLE001 - le risposte restano da classificare, si riprova
        session.rollback()
        log.exception("classificazione delle risposte non riuscita")
    finally:
        session.close()


def db() -> Iterator[Session]:
    session = get_session()
    try:
        yield session
    finally:
        session.close()


def forwarder() -> Sender | None:
    return sender_from_env()


def background_classifier() -> Callable[[Sender | None], None] | None:
    """Chi classifica in sottofondo dopo il webhook (sostituibile nei test)."""
    return classify_new_replies


Classifier = Annotated[Callable[[Sender | None], None] | None, Depends(background_classifier)]


def check_token(
    token: Annotated[str | None, Query()] = None,
    header: Annotated[str | None, Header(alias="X-Webhook-Token")] = None,
) -> None:
    expected = os.environ.get("WEBHOOK_TOKEN")
    # In produzione solo nell'intestazione: nell'indirizzo finirebbe nei log dei server.
    sent = header if production() else (header or token)
    if expected and not hmac.compare_digest(sent or "", expected):
        raise HTTPException(status_code=401, detail="token non valido")


def dev_only() -> None:
    """Il webhook di Mailpit scarica dal Mailpit locale: in produzione non esiste."""
    if production():
        raise HTTPException(status_code=404)


def _answer(result: InboundResult) -> dict[str, Any]:
    return {k: v for k, v in result.__dict__.items() if v not in (None, "")}


@app.get("/health")
def health() -> dict[str, str]:
    """Il processo risponde (non tocca il database: con il database giù non va riavviato)."""
    return {"stato": "ok"}


READY_ARGS = {"connect_timeout": 2}


@cache
def ready_engine() -> Engine:
    """Una connessione piccola e con un limite di tempo, solo per /ready."""
    return create_engine(database_url(), hide_parameters=True, pool_size=1, max_overflow=0,
                         pool_pre_ping=True, connect_args=READY_ARGS)  # fmt: skip


@app.get("/ready")
def ready() -> JSONResponse:
    """Pronto a lavorare: il database risponde entro 2 secondi. Nessun dettaglio dell'errore
    nella risposta (indirizzi, utenti): chi amministra lo trova nei log."""
    try:
        with ready_engine().connect() as conn:
            conn.execute(text("SET LOCAL statement_timeout = 2000"))
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - qualunque errore: non pronto
        log.warning("database non raggiungibile: %s", type(exc).__name__)
        return JSONResponse({"stato": "database non raggiungibile"}, status_code=503)
    return JSONResponse({"stato": "pronto"})


@app.post("/webhooks/inbound/mailpit", dependencies=[Depends(dev_only), Depends(check_token)])
def inbound_mailpit(
    summary: Annotated[dict[str, Any], Body()],
    session: Annotated[Session, Depends(db)],
    sender: Annotated[Sender | None, Depends(forwarder)],
    background: BackgroundTasks,
    classify: Classifier,
) -> dict[str, Any]:
    mailpit_id = str(summary.get("ID", ""))
    if not mailpit_id:
        raise HTTPException(status_code=422, detail="manca ID")
    try:
        raw = mailpit_raw(mailpit_id)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Mailpit non raggiungibile: {exc}") from exc
    result = ingest_raw(session, raw, sender)
    session.commit()
    # Le notifiche di Mailpit possono perdersi: si recupera anche quanto manca.
    try:
        caught_up = sync_mailpit(session, sender)
        session.commit()
    except (OSError, ValueError):
        caught_up = {}
    answer = _answer(result)
    recovered = sum(n for (outcome, _), n in caught_up.items() if outcome == "salvata")
    if recovered:
        answer["recuperate"] = recovered
    if classify is not None:
        background.add_task(classify, sender)
    return answer


@app.post("/webhooks/inbound", dependencies=[Depends(check_token)])
def inbound_generic(
    data: Annotated[dict[str, Any], Body()],
    session: Annotated[Session, Depends(db)],
    sender: Annotated[Sender | None, Depends(forwarder)],
    background: BackgroundTasks,
    classify: Classifier,
) -> dict[str, Any]:
    if not data.get("from") or not data.get("to"):
        raise HTTPException(status_code=422, detail="servono from e to")
    result = ingest_raw(session, email_from_json(data), sender, json_auth=data)
    if result.outcome == "da_riprovare":
        # Un file di configurazione non valido: con 200 il servizio di posta non la
        # rimanderebbe e la risposta del cliente andrebbe persa. Con 503 riprova più tardi.
        raise HTTPException(status_code=503, detail="configurazione non valida, riprovare",
                            headers={"Retry-After": "300"})  # fmt: skip
    session.commit()
    if classify is not None:
        background.add_task(classify, sender)
    return _answer(result)


# Le pagine dopo i webhook: le loro rotte generiche (/{pagina}) non coprono quelle sopra.
web.install(app)
