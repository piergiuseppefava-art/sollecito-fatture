"""Pagine e azioni dei solleciti (passo 4 del redesign).

`/solleciti` con quattro schede; `/solleciti/N` è la scheda di un sollecito: riepilogo,
testo modificabile con le variabili, anteprima dalla stessa funzione del salvataggio,
approvazione e invio. Ogni decisione passa dalle funzioni dei comandi, con l'autore.
"""

from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import QueryParams

from app.dunning.engine import DunningError, approve, discard
from app.dunning.manual import complete_task
from app.dunning.personalized import ExistingAction
from app.messaging.compose import ComposeError
from app.messaging.edit import EditError, edit_message, text_html
from app.messaging.pdf import letter_pdf
from app.models import Message
from app.models.enums import ActionKind, ActionStatus, MessageChannel
from app.sending.dispatcher import mark_sent_manually
from app.sending.transport import SendError
from web.context import Ctx
from web.errors import error_text
from web.formats import plural
from web.main import ActionCtx, PageCtx, flash, render
from web.routes.invoices import can_act, form_lists, notify, who
from web.views import dashboard as dashboard_view
from web.views import dunning as view

router = APIRouter()
DECISION_ERRORS = (DunningError, EditError, ComposeError, SendError, SQLAlchemyError,
                   ValueError)  # fmt: skip


def page(request: Request, c: Ctx, params=None, **extra) -> HTMLResponse:
    params = request.query_params if params is None else params
    return render(request, "pages/dunning.html", c, active="solleciti", title="Solleciti",
                  group="Gestione", **view.page_context(c, params), **extra)  # fmt: skip


def action_page(request: Request, c: Ctx, action_id: int) -> HTMLResponse:
    action = view.find(c, action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Sollecito non trovato.")
    v = view.action_view(c, action)
    return render(request, "pages/dunning_action.html", c, active="solleciti", group="Gestione",
                  title=f"{v.row.level} · {v.row.customer_name}", v=v)  # fmt: skip


def refreshed(response: Response, _request: Request | None = None) -> Response:
    """Dopo un'azione: la pagina da cui è partita (elenco o scheda) torna aggiornata."""
    response.headers.update({"HX-Retarget": "#shell", "HX-Reselect": "#shell",
                             "HX-Reswap": "outerHTML"})  # fmt: skip
    return response


def failed(text: str) -> Response:
    return notify(Response(status_code=204), f"Non fatto: {text}", "err", False)


def get_action(c: Ctx, action_id: int):
    action = view.find(c, action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Sollecito non trovato.")
    return action


def back(request: Request, c: Ctx, action_id: int | None = None, **extra) -> HTMLResponse:
    """La scheda del sollecito se l'azione parte da lì, altrimenti l'elenco."""
    referer = request.headers.get("hx-current-url", "")
    if action_id is not None and urlsplit(referer).path == f"/solleciti/{action_id}":
        return action_page(request, c, action_id)
    return page(request, c, QueryParams(urlsplit(referer).query), **extra)


# --- elenco ---------------------------------------------------------------------------------


@router.get("/solleciti", response_class=HTMLResponse)
def dunning_list(request: Request, c: PageCtx):
    return page(request, c)


@router.post("/solleciti/approva", response_class=HTMLResponse)
async def approve_many(request: Request, c: ActionCtx):
    can_act(c)
    data = await form_lists(request)
    ids = {int(x) for x in data.getlist("id") if x.isdigit()}
    if not ids:
        return failed("nessun sollecito selezionato")
    done = 0
    try:
        for action_id in sorted(ids):
            action = view.find(c, action_id)
            if action is not None and action.status == ActionStatus.PENDING_APPROVAL:
                approve(c.db, c.tenant, action, who(c), c.day)
                done += 1
        c.db.commit()
    except DECISION_ERRORS as exc:
        c.db.rollback()
        return failed(error_text(exc))
    return notify(refreshed(back(request, c), request),
                  plural(done, "sollecito approvato", "solleciti approvati"))  # fmt: skip


@router.post("/solleciti/invia", response_class=HTMLResponse)
async def send_ready(request: Request, c: ActionCtx):
    can_act(c)
    data = await form_lists(request)
    try:
        result = view.send(c, confirmed=data.get("conferma_volume") == "1")
        c.db.commit()
    except DECISION_ERRORS as exc:
        c.db.rollback()
        return failed(error_text(exc))
    text, kind = view.sent_text(result)
    if result.volume_blocked:
        text += ". Se è tutto giusto, usa «Invia comunque»."
    response = refreshed(back(request, c, volume_blocked=bool(result.volume_blocked)))
    return notify(response, text, kind)


@router.post("/solleciti/prepara", response_class=HTMLResponse)
def prepare(request: Request, c: ActionCtx):
    """Motore del giorno e testi: come «Prepara i solleciti» della dashboard."""
    can_act(c)
    try:
        text = dashboard_view.prepare(c)
        c.db.commit()
    except DECISION_ERRORS as exc:
        c.db.rollback()
        return failed(error_text(exc))
    return notify(refreshed(back(request, c)), text)


# --- sollecito personalizzato (prima di /solleciti/{id}) ----------------------------------------


@router.get("/solleciti/nuovo", response_class=HTMLResponse)
def new_page(request: Request, c: PageCtx):
    return render(request, "pages/dunning_new.html", c, active="solleciti", group="Gestione",
                  title="Nuovo sollecito", **view.new_context(c, request.query_params))  # fmt: skip


@router.post("/solleciti/nuovo/anteprima", response_class=HTMLResponse)
async def new_preview(request: Request, c: ActionCtx):
    can_act(c)
    choice = view.NewChoice.parse(await form_lists(request))
    p = view.new_preview(c, choice)
    return render(request, "partials/dunning_new_compose.html", c, p=p, v=p.view, draft=p.draft,
                  preview_doc=p.view.preview if p.view else None,
                  variables=view.VARIABLES)  # fmt: skip


@router.post("/solleciti/nuovo", response_class=HTMLResponse)
async def new_create(request: Request, c: ActionCtx):
    can_act(c)
    data = await form_lists(request)
    choice = view.NewChoice.parse(data)
    try:
        action = view.create_new(c, choice)
        c.db.commit()
    except ExistingAction as exc:
        c.db.rollback()
        return go_to(f"/solleciti/{exc.action_id}",
                     "C'è già un sollecito in corso per questo cliente: eccolo", "err")  # fmt: skip
    except DECISION_ERRORS as exc:
        c.db.rollback()
        return failed(error_text(exc))
    text, kind = "Sollecito creato e approvato", "ok"
    if action.kind == ActionKind.TASK:
        text = "Attività creata e approvata: è tra le attività da fare"
    elif data.get("invia") == "1" and action.channel == MessageChannel.EMAIL:
        try:
            text, kind = view.sent_text(view.send(c, only={action.id}))
            c.db.commit()
            if kind == "err":
                text = f"Creato e approvato, ma non inviato ora: {text}"
        except DECISION_ERRORS as exc:
            c.db.rollback()
            text, kind = f"Creato e approvato, ma non inviato ora: {error_text(exc)}", "err"
    return go_to(f"/solleciti/{action.id}", text, kind)


def go_to(url: str, text: str, kind: str = "ok") -> Response:
    """Pagina nuova (indirizzo diverso): htmx la carica intera, il messaggio la segue."""
    return flash(Response(status_code=200, headers={"HX-Redirect": url}), text, kind)


# --- un sollecito ---------------------------------------------------------------------------


@router.get("/solleciti/{action_id}", response_class=HTMLResponse)
def dunning_action(request: Request, c: PageCtx, action_id: int):
    return action_page(request, c, action_id)


@router.post("/solleciti/{action_id}/anteprima", response_class=HTMLResponse)
async def dunning_preview(request: Request, c: ActionCtx, action_id: int):
    """Anteprima del testo scritto, senza salvare: variabili sostituite e controllo dei dati."""
    action = get_action(c, action_id)
    data = await form_lists(request)
    try:
        draft = view.preview(c, action, data.get("oggetto") or "", data.get("testo") or "")
    except DECISION_ERRORS as exc:
        return failed(error_text(exc))
    v = view.action_view(c, action)
    doc = view.email_document(draft.body_html or text_html(draft.body_text), draft.subject, v.lang)
    return render(request, "partials/email_preview.html", c, v=v, draft=draft, preview_doc=doc)


async def decide(request: Request, c: Ctx, action_id: int, fn) -> Response:
    can_act(c)
    action = get_action(c, action_id)
    data = await form_lists(request)
    try:
        text = fn(action, data)
        c.db.commit()
    except DECISION_ERRORS as exc:
        c.db.rollback()
        return failed(error_text(exc))
    if isinstance(text, tuple):  # (testo, tono)
        text, kind = text
    else:
        kind = "ok"
    return notify(refreshed(back(request, c, action_id), request), text, kind)


@router.post("/solleciti/{action_id}/testo", response_class=HTMLResponse)
async def dunning_save_text(request: Request, c: ActionCtx, action_id: int):
    def run(action, data):
        edit_message(c.db, c.cfg, c.tenant, action, data.get("oggetto") or "",
                     data.get("testo") or "", who(c))  # fmt: skip
        return "Testo salvato"

    return await decide(request, c, action_id, run)


@router.post("/solleciti/{action_id}/genera", response_class=HTMLResponse)
async def dunning_compose(request: Request, c: ActionCtx, action_id: int):
    def run(action, _data):
        view.compose(c, action)
        return "Testo generato"

    return await decide(request, c, action_id, run)


@router.post("/solleciti/{action_id}/approva", response_class=HTMLResponse)
async def dunning_approve(request: Request, c: ActionCtx, action_id: int):
    can_act(c)
    action = get_action(c, action_id)
    data = await form_lists(request)
    try:
        if "testo" in data:  # il testo com'è sullo schermo, salvato e controllato prima
            edit_message(c.db, c.cfg, c.tenant, action, data.get("oggetto") or "",
                         data.get("testo") or "", who(c))  # fmt: skip
        text = view.approve_action(c, action)
        c.db.commit()  # l'approvazione resta anche se l'invio subito non riesce
    except DECISION_ERRORS as exc:
        c.db.rollback()
        return failed(error_text(exc))
    kind = "ok"
    if data.get("invia") == "1" and action.channel != MessageChannel.PEC:
        try:
            result = view.send(c, only={action.id})
            c.db.commit()
            text, kind = view.sent_text(result)
            if kind == "err":
                text = f"Approvato, ma non inviato ora: {text}"
        except DECISION_ERRORS as exc:
            c.db.rollback()
            text, kind = f"Approvato, ma non inviato ora: {error_text(exc)}", "err"
    return notify(refreshed(back(request, c, action_id), request), text, kind)


@router.post("/solleciti/{action_id}/invia", response_class=HTMLResponse)
async def dunning_send_one(request: Request, c: ActionCtx, action_id: int):
    def run(action, _data):
        return view.sent_text(view.send(c, only={action.id}))

    return await decide(request, c, action_id, run)


@router.post("/solleciti/{action_id}/scarta", response_class=HTMLResponse)
async def dunning_discard(request: Request, c: ActionCtx, action_id: int):
    def run(action, data):
        days = data.get("giorni") or ""
        retry = int(days) if days.isdigit() else None
        discard(c.db, c.tenant, c.cfg, action, who(c), data.get("motivo") or "", c.day,
                retry_days=retry)  # fmt: skip
        if retry:
            return f"Rimandato: il sistema lo ripropone dal {c.day + timedelta(days=retry):%d/%m}"
        return "Scartato"

    return await decide(request, c, action_id, run)


@router.post("/solleciti/{action_id}/fatta", response_class=HTMLResponse)
async def dunning_task_done(request: Request, c: ActionCtx, action_id: int):
    def run(action, data):
        complete_task(c.db, c.tenant, action, who(c), data.get("esito") or "", on=c.day)
        return "Attività segnata come fatta"

    return await decide(request, c, action_id, run)


@router.post("/solleciti/{action_id}/pec-inviata", response_class=HTMLResponse)
async def dunning_pec_sent(request: Request, c: ActionCtx, action_id: int):
    def run(action, _data):
        mark_sent_manually(c.db, c.tenant, action, who(c), c.day)
        return "PEC registrata come inviata"

    return await decide(request, c, action_id, run)


@router.get("/solleciti/{action_id}/lettera.pdf")
def dunning_letter(c: PageCtx, action_id: int):
    """Lettera da allegare alla PEC (stesso testo del messaggio)."""
    action = get_action(c, action_id)
    msg = c.db.get(Message, action.message_id) if action.message_id else None
    if msg is None or action.channel != MessageChannel.PEC:
        raise HTTPException(status_code=404, detail="Lettera non disponibile.")
    name = f"sollecito-{action.id}.pdf"
    return Response(letter_pdf(msg.subject, msg.body_text), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})  # fmt: skip
