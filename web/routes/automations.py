"""Automazioni (passo 6 del redesign): configurazione in sola lettura, modelli dei testi e
interruttore degli invii per gli amministratori."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.sending.dispatcher import pause_sending, resume_sending
from web.context import Ctx
from web.main import ActionCtx, PageCtx, render
from web.routes.invoices import form_lists, notify, who
from web.views import automations as view

router = APIRouter()


def page(request: Request, c: Ctx) -> HTMLResponse:
    return render(request, "pages/automations.html", c, active="automazioni",
                  title="Automazioni", group="Sistema", **view.page_context(c))  # fmt: skip


@router.get("/automazioni", response_class=HTMLResponse)
def automations_page(request: Request, c: PageCtx):
    return page(request, c)


@router.get("/automazioni/modelli/{name}", response_class=HTMLResponse)
def template_panel(request: Request, c: PageCtx, name: str, lingua: str = "it"):
    data = view.template_context(c, name, lingua)
    if data is None:
        raise HTTPException(status_code=404, detail="Modello non trovato.")
    return render(request, "partials/template_panel.html", c, t=data)


def _admin(c: Ctx) -> None:
    if c.login.user.role != "admin":
        raise HTTPException(status_code=403, detail="Solo un amministratore può farlo.")


def _done(request: Request, c: Ctx, text: str) -> Response:
    c.db.commit()
    response = page(request, c)
    response.headers.update({"HX-Retarget": "#shell", "HX-Reselect": "#shell",
                             "HX-Reswap": "outerHTML"})  # fmt: skip
    return notify(response, text, changed=False)


@router.post("/automazioni/sospendi", response_class=HTMLResponse)
async def pause(request: Request, c: ActionCtx):
    _admin(c)
    reason = ((await form_lists(request)).get("motivo") or "").strip()
    if not reason:
        return notify(Response(status_code=204), "Scrivi il motivo della sospensione.", "err",
                      False)  # fmt: skip
    pause_sending(c.db, c.tenant, who(c), reason[:500], c.day)
    return _done(request, c, "Invii sospesi: da adesso non parte nessun messaggio")


@router.post("/automazioni/riprendi", response_class=HTMLResponse)
def resume(request: Request, c: ActionCtx):
    _admin(c)
    resume_sending(c.db, c.tenant, who(c), c.day)
    return _done(request, c, "Invii ripresi: partono al prossimo invio, dopo i controlli")
