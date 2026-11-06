"""Server HTTP: webhook di ricezione delle risposte (Fase 8).

uv run uvicorn app.api.main:app --port 8000
mailpit --webhook-url http://127.0.0.1:8000/webhooks/inbound/mailpit

- POST /webhooks/inbound/mailpit: Mailpit avvisa che è arrivato un messaggio (riassunto
  JSON con "ID"); l'email completa si scarica dall'API locale di Mailpit.
- POST /webhooks/inbound: JSON già normalizzato (from, to, cc, subject, text, html,
  message_id, in_reply_to), per un servizio reale (Postmark, SES) più avanti.
Se WEBHOOK_TOKEN è impostato in .env, va passato come ?token=... (Mailpit lo mette nell'URL).
"""

import hmac
import os
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import Body, Depends, FastAPI, HTTPException, Query
from sqlalchemy.orm import Session

from app.db import get_session
from app.messaging.inbound import (
    InboundResult,
    email_from_json,
    ingest_raw,
    mailpit_raw,
    sync_mailpit,
)
from app.messaging.send import Sender, sender_from_env

app = FastAPI(title="Sollecito", version="0.1")


def db() -> Iterator[Session]:
    session = get_session()
    try:
        yield session
    finally:
        session.close()


def forwarder() -> Sender | None:
    return sender_from_env()


def check_token(token: Annotated[str | None, Query()] = None) -> None:
    expected = os.environ.get("WEBHOOK_TOKEN")
    if expected and not hmac.compare_digest(token or "", expected):
        raise HTTPException(status_code=401, detail="token non valido")


def _answer(result: InboundResult) -> dict[str, Any]:
    return {k: v for k, v in result.__dict__.items() if v not in (None, "")}


@app.get("/health")
def health() -> dict[str, str]:
    return {"stato": "ok"}


@app.post("/webhooks/inbound/mailpit", dependencies=[Depends(check_token)])
def inbound_mailpit(
    summary: Annotated[dict[str, Any], Body()],
    session: Annotated[Session, Depends(db)],
    sender: Annotated[Sender | None, Depends(forwarder)],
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
    return answer


@app.post("/webhooks/inbound", dependencies=[Depends(check_token)])
def inbound_generic(
    data: Annotated[dict[str, Any], Body()],
    session: Annotated[Session, Depends(db)],
    sender: Annotated[Sender | None, Depends(forwarder)],
) -> dict[str, Any]:
    if not data.get("from") or not data.get("to"):
        raise HTTPException(status_code=422, detail="servono from e to")
    result = ingest_raw(session, email_from_json(data), sender)
    session.commit()
    return _answer(result)
