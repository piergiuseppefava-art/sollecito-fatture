"""Pagine e azioni dei clienti (passo 5 del redesign).

`/clienti` elenco con lo stato; `/clienti/N` scheda con la situazione economica e, a schede,
fatture, pagamenti, solleciti, promesse e blocchi, note, referenti. Le azioni passano dalle
funzioni dei comandi, con l'autore; i dati anagrafici arrivano solo dall'importazione.
"""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import QueryParams

from app import pipeline
from app.customer_admin import AdminError, add_contact, add_note, set_active, set_primary
from app.dunning.engine import DunningError
from app.dunning.manual import block, promise, release
from app.models import Contact, Customer
from app.models.enums import ContactRole, HoldReason, PromiseSource
from web.context import Ctx
from web.errors import error_text
from web.main import ActionCtx, PageCtx, render
from web.routes.invoices import can_act, form_lists, notify, who
from web.views import customers as view

router = APIRouter()
ERRORS = (AdminError, DunningError, SQLAlchemyError, ValueError)


@router.get("/clienti", response_class=HTMLResponse)
def customer_list(request: Request, c: PageCtx):
    response = render(request, "pages/customers.html", c, active="clienti", title="Clienti",
                      group="Gestione", **view.list_context(c, request.query_params))  # fmt: skip
    if request.headers.get("hx-trigger") == "customer-filters":
        response.headers["HX-Push-Url"] = view.Filters.parse(request.query_params).url()
    return response


@router.get("/clienti/esporta")
def customer_export(c: PageCtx, request: Request):
    disposition = {"Content-Disposition": 'attachment; filename="clienti.csv"'}
    return Response(view.export_csv(c, request.query_params), media_type="text/csv",
                    headers=disposition)  # fmt: skip


def detail(request: Request, c: Ctx, customer_id: int, tab: str | None = None) -> HTMLResponse:
    data = view.detail_context(c, customer_id, tab or request.query_params.get("scheda"))
    if data is None:
        raise HTTPException(status_code=404, detail="Cliente non trovato.")
    return render(request, "pages/customer.html", c, active="clienti", group="Gestione",
                  title=data["d"].customer.legal_name, **data)  # fmt: skip


@router.get("/clienti/{customer_id}", response_class=HTMLResponse)
def customer_page(request: Request, c: PageCtx, customer_id: int):
    return detail(request, c, customer_id)


def get_customer(c: Ctx, customer_id: int) -> Customer:
    customer = c.db.get(Customer, customer_id)
    if customer is None or customer.tenant_id != c.tenant.id:
        raise HTTPException(status_code=404, detail="Cliente non trovato.")
    return customer


async def act(request: Request, c: Ctx, customer_id: int, fn) -> Response:
    """Azione sulla scheda: commit e scheda aggiornata sulla stessa scheda interna."""
    can_act(c)
    customer = get_customer(c, customer_id)
    data = await form_lists(request)
    try:
        text = fn(customer, data)
        c.db.commit()
    except ERRORS as exc:
        c.db.rollback()
        return notify(Response(status_code=204), f"Non fatto: {error_text(exc)}", "err", False)
    tab = data.get("scheda") or QueryParams(request.headers.get("hx-current-url", "")
                                            .partition("?")[2]).get("scheda")  # fmt: skip
    response = detail(request, c, customer_id, tab)
    response.headers.update({"HX-Retarget": "#shell", "HX-Reselect": "#shell",
                             "HX-Reswap": "outerHTML"})  # fmt: skip
    return notify(response, text)


@router.post("/clienti/{customer_id}/nota", response_class=HTMLResponse)
async def customer_note(request: Request, c: ActionCtx, customer_id: int):
    def run(customer, data):
        add_note(c.db, c.tenant, customer, who(c), data.get("testo") or "")
        return "Nota aggiunta"

    return await act(request, c, customer_id, run)


@router.post("/clienti/{customer_id}/referente", response_class=HTMLResponse)
async def customer_contact(request: Request, c: ActionCtx, customer_id: int):
    def run(customer, data):
        role = data.get("ruolo") or ContactRole.ADMINISTRATION
        add_contact(c.db, c.tenant, customer, who(c), data.get("email") or "", role=role,
                    name=data.get("nome"), primary=data.get("principale") == "1")  # fmt: skip
        return "Referente aggiunto"

    return await act(request, c, customer_id, run)


@router.post("/clienti/{customer_id}/referente/{contact_id}/{what}", response_class=HTMLResponse)
async def customer_contact_change(request: Request, c: ActionCtx, customer_id: int,
                                  contact_id: int, what: str):  # fmt: skip
    if what not in ("principale", "attiva", "disattiva"):
        raise HTTPException(status_code=404)

    def run(customer, _data):
        contact = c.db.get(Contact, contact_id)
        if contact is None or (contact.tenant_id, contact.customer_id) != (
            c.tenant.id,
            customer.id,
        ):
            raise AdminError("referente non trovato")
        if what == "principale":
            set_primary(c.db, c.tenant, contact, who(c))
            return f"{contact.email}: ora è il referente principale"
        set_active(c.db, c.tenant, contact, who(c), what == "attiva")
        return f"{contact.email}: {'riattivato' if what == 'attiva' else 'disattivato'}"

    return await act(request, c, customer_id, run)


@router.post("/clienti/{customer_id}/promessa", response_class=HTMLResponse)
async def customer_promise(request: Request, c: ActionCtx, customer_id: int):
    def run(customer, data):
        when = view.parse_date(data.get("data"))
        if when is None:
            raise DunningError("serve la data promessa")
        source = data.get("fonte") or PromiseSource.PHONE
        row = promise(c.db, c.tenant, customer, who(c), when, on=c.day,
                      amount=view.parse_amount(data.get("importo")), source=source,
                      cfg=c.cfg)  # fmt: skip
        composed, _ = pipeline.compose_messages(c.db, c.cfg, c.tenant)
        text = f"Promessa registrata: solleciti sospesi fino al {row.promised_date:%d/%m/%Y}"
        if sum(composed.values()):
            text += "; l'avviso di conferma al cliente è tra i solleciti da approvare"
        return text

    return await act(request, c, customer_id, run)


@router.post("/clienti/{customer_id}/blocca", response_class=HTMLResponse)
async def customer_block(request: Request, c: ActionCtx, customer_id: int):
    def run(customer, data):
        reason = data.get("ragione") or HoldReason.OTHER
        until = view.parse_date(data.get("fino"))
        block(c.db, c.tenant, customer, who(c), data.get("motivo") or "", on=c.day,
              reason=reason, until=until)  # fmt: skip
        return "Solleciti bloccati" + (f" fino al {until:%d/%m/%Y}" if until else " fino a revoca")

    return await act(request, c, customer_id, run)


@router.post("/clienti/{customer_id}/sblocca/{hold_id}", response_class=HTMLResponse)
async def customer_release(request: Request, c: ActionCtx, customer_id: int, hold_id: int):
    def run(customer, _data):
        hold = release(c.db, c.tenant, hold_id, who(c), on=c.day)
        if hold.customer_id != customer.id:
            raise DunningError("blocco di un altro cliente")
        return "Blocco tolto: i solleciti riprendono dal prossimo giro"

    return await act(request, c, customer_id, run)
