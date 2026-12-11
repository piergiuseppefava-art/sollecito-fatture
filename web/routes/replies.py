"""Risposte dei clienti da guardare (scheda «Risposte» dei Solleciti): le stesse funzioni dei
comandi `app.replies.cli` (chiudi, riclassifica, collega, contatto, referente), con l'autore."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import QueryParams

from app.models import Customer
from app.models.enums import ContactRole
from app.replies.manual import (
    ReplyError,
    add_sender_as_contact,
    close_reply,
    confirm_contact,
    link_reply,
    reject_contact,
    reset_reply,
)
from web.errors import error_text
from web.main import ActionCtx
from web.routes.dunning import page
from web.routes.invoices import can_act, form_lists, notify, who

router = APIRouter()
ACTIONS = {"gestita", "riclassifica", "collega", "contatto-conferma", "contatto-rifiuta",
           "referente"}  # fmt: skip


@router.post("/solleciti/risposte/{message_id}/{what}", response_class=HTMLResponse)
async def reply_action(request: Request, c: ActionCtx, message_id: int, what: str):
    if what not in ACTIONS:
        raise HTTPException(status_code=404)
    can_act(c)
    data = await form_lists(request)
    me = who(c)
    try:
        if what == "gestita":
            close_reply(c.db, c.tenant, message_id, me, (data.get("nota") or "").strip()[:500])
            text = "Risposta gestita: tolta dalla coda"
        elif what == "riclassifica":
            reset_reply(c.db, c.tenant, message_id, me)
            text = "Sarà classificata di nuovo al prossimo «Ricevi le risposte»"
        elif what == "collega":
            raw = data.get("cliente") or ""
            customer = c.db.get(Customer, int(raw)) if raw.isdigit() else None
            if customer is None or customer.tenant_id != c.tenant.id:
                raise ReplyError("scegli il cliente")
            link_reply(c.db, c.tenant, message_id, customer, me)
            text = f"Collegata a {customer.legal_name}: sarà classificata al prossimo «Ricevi»"
        elif what == "contatto-conferma":
            contact = confirm_contact(c.db, c.tenant, message_id, me,
                                      deactivate_sender=not data.get("lascia"))  # fmt: skip
            text = f"Nuovo referente: {contact.email}"
        elif what == "contatto-rifiuta":
            reject_contact(c.db, c.tenant, message_id, me)
            text = "Proposta di contatto rifiutata"
        else:
            role = data.get("ruolo") or ContactRole.OTHER
            contact = add_sender_as_contact(c.db, c.tenant, message_id, me, role)
            text = f"{contact.email} è un referente: «Classifica di nuovo» per farla agire"
        c.db.commit()
    except (ReplyError, SQLAlchemyError) as exc:
        c.db.rollback()
        return notify(Response(status_code=204), f"Non fatto: {error_text(exc)}", "err", False)
    referer = QueryParams(request.headers.get("hx-current-url", "").partition("?")[2])
    params = QueryParams({**dict(referer), "scheda": "risposte"})
    response = page(request, c, params)
    response.headers.update({"HX-Retarget": "#shell", "HX-Reselect": "#shell",
                             "HX-Reswap": "outerHTML"})  # fmt: skip
    return notify(response, text)
