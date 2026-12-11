"""Impostazioni (passo 6 del redesign): dati dell'azienda in sola lettura e password."""

import time

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from web import auth
from web.main import FAILS, ActionCtx, PageCtx, _too_many, render
from web.routes.invoices import form_lists, notify
from web.views import settings as view

router = APIRouter()


@router.get("/impostazioni", response_class=HTMLResponse)
def settings_page(request: Request, c: PageCtx):
    return render(request, "pages/settings.html", c, active="impostazioni", title="Impostazioni",
                  group="Sistema", **view.page_context(c, request.query_params))  # fmt: skip


@router.post("/impostazioni/password")
async def change_password(request: Request, c: ActionCtx):
    """Ogni ruolo cambia la propria password (anche chi è in sola lettura)."""
    data = await form_lists(request)
    keys = [f"email:{c.login.user.email}"]  # stesso limite dell'accesso: 5 in 15 minuti
    if _too_many(keys):
        return notify(Response(status_code=204), "Troppi tentativi sbagliati. Riprova tra "
                      "qualche minuto.", "err", False)  # fmt: skip
    try:
        await run_in_threadpool(auth.change_password, c.db, c.login, data.get("attuale") or "",
                                data.get("nuova") or "", data.get("ripeti") or "")  # fmt: skip
    except ValueError as exc:
        if isinstance(exc, auth.WrongPassword):
            FAILS[keys[0]].append(time.monotonic())
        c.db.commit()  # resta il tentativo sbagliato tra gli eventi
        return notify(Response(status_code=204), f"Password non cambiata: {exc}", "err", False)
    c.db.commit()
    response = settings_page(request, c)  # modulo di nuovo vuoto
    response.headers.update({"HX-Retarget": "#shell", "HX-Reselect": "#shell",
                             "HX-Reswap": "outerHTML"})  # fmt: skip
    return notify(response, "Password cambiata; le altre sessioni sono chiuse", changed=False)
