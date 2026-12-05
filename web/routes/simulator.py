"""Simulatore della demo: una risposta «del cliente» spedita a Mailpit (mai altrove)."""

import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.messaging.cli import simulated_reply
from app.models import Message
from app.models.enums import MessageDirection, MessageStatus
from app.sending.transport import SendError, mailpit_sender
from web.context import Ctx
from web.main import ActionCtx, PageCtx, render
from web.routes.invoices import can_act, form_lists, notify
from web.views import simulator as view

router = APIRouter()
MAX_TEXT = 4000


def _demo_only(c: Ctx) -> None:
    if not c.demo:
        raise HTTPException(status_code=404)


@router.get("/demo/simulatore", response_class=HTMLResponse)
def simulator_panel(request: Request, c: PageCtx):
    _demo_only(c)
    return render(request, "partials/simulator.html", c,
                  **view.panel_context(c, request.query_params))  # fmt: skip


@router.post("/demo/simulatore")
async def simulator_send(request: Request, c: ActionCtx):
    _demo_only(c)
    can_act(c)
    data = await form_lists(request)
    raw = data.get("messaggio") or ""
    msg = c.db.get(Message, int(raw)) if raw.isdigit() else None
    if (msg is None or msg.tenant_id != c.tenant.id or msg.direction != MessageDirection.OUTBOUND
            or msg.status != MessageStatus.SENT):  # fmt: skip
        return notify(Response(status_code=204), "Scegli un'email inviata", "err", False)
    text = (data.get("testo") or "").strip()[:MAX_TEXT]
    if not text:
        return notify(Response(status_code=204), "Scrivi il testo della risposta", "err", False)
    other = (data.get("mittente") or "").strip() or None
    if other and ("@" not in other or any(ch in other for ch in "\r\n<>,; ")):
        return notify(Response(status_code=204), "Il mittente non è un indirizzo email", "err",
                      False)  # fmt: skip
    try:
        mailpit_sender().send(simulated_reply(c.cfg, msg, text, other, no_refs=bool(other)))
    except (SendError, OSError) as exc:
        return notify(Response(status_code=204), f"Mailpit non raggiungibile: {exc}", "err",
                      False)  # fmt: skip
    response = notify(
        Response(status_code=204),
        "Risposta nella casella di prova: ora «Ricevi le risposte»",
        changed=False,
    )
    events = json.loads(response.headers["HX-Trigger"]) | {"drawer-close": True}
    response.headers["HX-Trigger"] = json.dumps(events)
    return response
