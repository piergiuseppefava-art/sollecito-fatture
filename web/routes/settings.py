"""Impostazioni (passo 6 del redesign): dati dell'azienda in sola lettura e password."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from web import attempts, auth
from web.main import ActionCtx, PageCtx, render
from web.routes.invoices import form_lists, notify
from web.views import settings as view

router = APIRouter()


@router.get("/impostazioni", response_class=HTMLResponse)
def settings_page(request: Request, c: PageCtx):
    return render(request, "pages/settings.html", c, active="impostazioni", title="Impostazioni",
                  group="Sistema", **view.page_context(c, request.query_params))  # fmt: skip


@router.post("/impostazioni/password")
def change_password(request: Request, c: ActionCtx):
    """Ogni ruolo cambia la propria password (anche chi è in sola lettura)."""
    data = form_lists(request)
    keys = [f"email:{c.login.user.email}"]  # stesso limite dell'accesso (web/attempts.py)
    mine = attempts.reserve(c.db, keys)  # prenotato prima di contare: vale anche in parallelo
    c.db.commit()
    wait = attempts.wait_seconds(c.db, keys, exclude=mine)
    if wait:
        attempts.release(c.db, mine)
        c.db.commit()
        return notify(Response(status_code=204), attempts.message(wait), "err", False)
    try:
        auth.change_password(c.db, c.login, data.get("attuale") or "",
                             data.get("nuova") or "", data.get("ripeti") or "")  # fmt: skip
    except ValueError as exc:  # nessuna modifica in sospeso, solo l'evento del rifiuto
        if not isinstance(exc, auth.WrongPassword):  # solo la password sbagliata conta
            attempts.release(c.db, mine)
        c.db.commit()  # resta il tentativo sbagliato tra gli eventi
        return notify(Response(status_code=204), f"Password non cambiata: {exc}", "err", False)
    attempts.release(c.db, mine)
    c.db.commit()
    response = settings_page(request, c)  # modulo di nuovo vuoto
    response.headers.update({"HX-Retarget": "#shell", "HX-Reselect": "#shell",
                             "HX-Reswap": "outerHTML"})  # fmt: skip
    return notify(response, "Password cambiata; le altre sessioni sono chiuse", changed=False)
