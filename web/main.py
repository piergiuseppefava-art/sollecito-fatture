"""Interfaccia web: pagine HTML servite dal server FastAPI, aggiornate con htmx.

    uv run uvicorn app.api.main:app --port 8000      →  http://127.0.0.1:8000

`install(app)` aggiunge pagine, file statici, intestazioni di sicurezza e il ritorno alla
pagina di accesso a chi non è entrato. Ogni pagina riceve un `Ctx` (`page_ctx`); ogni POST
passa anche dal controllo CSRF (`action_ctx`). I moduli sono `application/x-www-form-
urlencoded`: `action_ctx` li legge una volta (`form_data`), i file caricati li legge
`uploads`. Le route sono funzioni normali, non async: FastAPI le esegue in un thread, così
le query al database (sincrone) non fermano il ciclo degli eventi che serve tutti.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qs, quote, unquote

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.datastructures import MultiDict

from app.sending.transport import SendError
from web import attempts, auth
from web.charts import sparkline
from web.context import Ctx, database_name, db, is_demo, make_ctx, working_day
from web.errors import error_text
from web.formats import FILTERS
from web.icons import icon
from web.nav import GROUPS
from web.notifications import notices
from web.search import search
from web.views import dashboard as dashboard_view

HERE = Path(__file__).parent
FLASH = "sollecito_avviso"
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters.update(FILTERS)
templates.env.globals.update(icon=icon, nav_groups=GROUPS, sparkline=sparkline)
router = APIRouter()

Db = Annotated[Session, Depends(db)]


class NotLoggedIn(Exception):
    pass


# --- contesto, sicurezza, moduli -----------------------------------------------------------


def page_ctx(request: Request, session: Db) -> Ctx:
    login = auth.current(session, request.cookies.get(auth.COOKIE))
    if login is None:
        raise NotLoggedIn
    return make_ctx(session, login)


def form_data(request: Request) -> MultiDict:
    """Il modulo della richiesta, letto da `action_ctx` (ogni POST passa da lì)."""
    data = getattr(request.state, "form", None)
    if data is None:
        raise RuntimeError("modulo non letto: la route deve usare ActionCtx")
    return data


async def _read_form(request: Request) -> MultiDict:
    if request.headers.get("content-type", "").startswith("multipart/"):
        return MultiDict()  # file caricati: li legge `uploads`, dopo questo controllo
    body = (await request.body()).decode("utf-8", errors="replace")
    return MultiDict([(k, v) for k, vs in parse_qs(body, keep_blank_values=True).items()
                      for v in vs])  # fmt: skip


def same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin or origin == "null":
        return origin is None
    return origin.split("://", 1)[-1] == request.headers.get("host")


# Azioni concesse anche alla sola lettura: riguardano solo chi le fa, non i dati dell'azienda.
OPEN_TO_ALL = {"/esci", "/impostazioni/password", "/componenti/prova"}


async def action_ctx(request: Request, c: Annotated[Ctx, Depends(page_ctx)]) -> Ctx:
    """Ogni POST passa da qui: stessa origine, codice CSRF e, in un posto solo, il ruolo.
    È l'unica parte async (legge il corpo della richiesta); niente database qui: `page_ctx`
    gira in un thread, il confronto del codice no."""
    request.state.form = await _read_form(request)
    sent = request.headers.get("x-csrf-token") or request.state.form.get("csrf")
    if not same_origin(request) or not auth.csrf_ok(c.login, sent):
        raise HTTPException(status_code=403, detail="Richiesta non valida: ricarica la pagina.")
    if not c.login.can_act and request.url.path not in OPEN_TO_ALL:
        raise HTTPException(status_code=403, detail="Il tuo ruolo è di sola lettura.")
    return c


PageCtx = Annotated[Ctx, Depends(page_ctx)]
ActionCtx = Annotated[Ctx, Depends(action_ctx)]


@dataclass
class Uploaded:
    files: list[tuple[str, bytes]]
    fields: dict[str, str]


def uploads(max_files: int, max_part_size: int, default_name: str):
    """Dipendenza async che legge i file caricati: dopo `action_ctx` (CSRF e ruolo), così
    nessun file si legge per chi non può agire; la route resta una funzione normale."""

    async def read(request: Request, _c: ActionCtx) -> Uploaded:
        form = await request.form(max_files=max_files, max_part_size=max_part_size)
        files = [(u.filename or default_name, await u.read())
                 for u in form.getlist("file") if hasattr(u, "read")]  # fmt: skip
        fields = {k: v for k, v in form.multi_items() if isinstance(v, str)}
        return Uploaded(files, fields)

    return read


def safe_next(target: str | None) -> str:
    """Solo percorsi di questo sito dopo l'accesso (niente //altro-sito o http://...)."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return "/"


def toast(response: Response, text: str, kind: str = "ok") -> Response:
    """Messaggio a comparsa dopo un'azione htmx (lo mostra `app.js`)."""
    response.headers["HX-Trigger"] = json.dumps({"toast": {"kind": kind, "text": text}})
    return response


def flash(response: Response, text: str, kind: str = "ok") -> Response:
    """Messaggio a comparsa dopo un reindirizzamento (si mostra nella pagina successiva)."""
    response.set_cookie(FLASH, quote(json.dumps({"kind": kind, "text": text})), max_age=60,
                        httponly=True, samesite="lax", secure=auth.secure_cookies())  # fmt: skip
    return response


def render(request: Request, name: str, c: Ctx | None = None, **data) -> HTMLResponse:
    """Una pagina (o un pezzo di pagina per htmx) con il contesto comune."""
    pending_flash = None
    if raw := request.cookies.get(FLASH):
        try:
            pending_flash = json.loads(unquote(raw))
        except ValueError:
            pending_flash = None
    common = {"demo": is_demo(), "flash": pending_flash,
              "sample_data": not auth.secure_cookies()}  # fmt: skip
    if c is not None:
        common |= {
            "c": c,
            "login": c.login,
            "company": c.cfg.legal_name,
            "csrf": c.login.session.csrf_token,
            "notice_count": len(notices(c)),
            "today": c.day,
            "database": database_name(),
        }
    response = templates.TemplateResponse(request, name, common | data)
    if pending_flash is not None:
        response.delete_cookie(FLASH)
    return response


# --- accesso -------------------------------------------------------------------------------


@router.get("/accedi", response_class=HTMLResponse)
def login_page(request: Request, session: Db, dopo: str = "/"):
    if auth.current(session, request.cookies.get(auth.COOKIE)):
        return RedirectResponse(safe_next(dopo), status_code=303)
    return render(request, "login.html", dopo=safe_next(dopo), error=None, email="")


@router.post("/accedi", response_class=HTMLResponse)
def login_submit(
    request: Request,
    session: Db,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    dopo: Annotated[str | None, Form()] = None,
):
    """Funzione normale, non async: FastAPI la esegue in un thread, così le query e scrypt
    (un quarto di secondo) non fermano il ciclo degli eventi che serve tutti."""
    email, target = email.strip().lower(), safe_next(dopo)
    keys = [f"ip:{request.client.host if request.client else '?'}", f"email:{email}"]
    if not same_origin(request):
        raise HTTPException(status_code=403, detail="Richiesta non valida.")
    # Prima si prenota il tentativo (salvato), poi si contano quelli degli altri:
    # le richieste in parallelo si vedono a vicenda (web/attempts.py).
    mine = attempts.reserve(session, keys)
    session.commit()
    error = None
    wait = attempts.wait_seconds(session, keys, exclude=mine)
    if wait:
        attempts.release(session, mine)  # respinto senza provare: non conta come errore
        error = attempts.message(wait)
    else:
        user = auth.authenticate(session, email, password)
        if user is None:
            error = "Email o password non corrette."  # la prenotazione resta come errore
    if error:
        session.commit()  # il registro dei tentativi rifiutati
        return render(request, "login.html", dopo=target, error=error, email=email)
    token = auth.open_session(session, user)
    attempts.release(session, mine)
    attempts.clear(session, keys[1])
    session.commit()
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_HOURS * 3600, httponly=True,
                        samesite="lax", secure=auth.secure_cookies())  # fmt: skip
    return response


@router.post("/esci")
def logout(request: Request, c: ActionCtx):
    auth.close_session(c.db, request.cookies.get(auth.COOKIE))
    c.db.commit()
    response = RedirectResponse("/accedi", status_code=303)
    response.delete_cookie(auth.COOKIE)
    if request.headers.get("hx-request"):
        response = Response(status_code=204, headers={"HX-Redirect": "/accedi"})
        response.delete_cookie(auth.COOKIE)
    return response


# --- intestazione: ricerca e notifiche ------------------------------------------------------


@router.get("/cerca", response_class=HTMLResponse)
def search_results(request: Request, c: PageCtx, q: str = ""):
    return render(request, "partials/search_results.html", c, q=q.strip(), hits=search(c, q))


@router.get("/notifiche", response_class=HTMLResponse)
def notifications(request: Request, c: PageCtx):
    return render(request, "partials/notifications.html", c, items=notices(c))


# --- pagine --------------------------------------------------------------------------------


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, c: PageCtx):
    return render(request, "pages/dashboard.html", c, active="dashboard", title="Dashboard",
                  group=None, todo=notices(c), **dashboard_view.context(c))  # fmt: skip


def run_action(request: Request, c: Ctx, fn, page) -> Response:
    """Azione di una persona: commit e pagina aggiornata con il messaggio, o annulla tutto."""
    if not c.login.can_act:
        raise HTTPException(status_code=403, detail="Il tuo ruolo è di sola lettura.")
    try:
        text = fn(c)
        c.db.commit()
    except (ValueError, SendError, SQLAlchemyError) as exc:
        c.db.rollback()
        return toast(Response(status_code=204), f"Non fatto: {error_text(exc)}", "err")
    return toast(page(request, c), text)


@router.post("/azioni/prepara-solleciti", response_class=HTMLResponse)
def prepare_dunning(request: Request, c: ActionCtx):
    return run_action(request, c, dashboard_view.prepare, dashboard)


@router.post("/azioni/ricevi-risposte", response_class=HTMLResponse)
def receive_replies(request: Request, c: ActionCtx):
    return run_action(request, c, dashboard_view.receive, dashboard)


def catalog_only() -> None:
    """Il catalogo dei componenti e le sue prove esistono solo fuori produzione."""
    if auth.secure_cookies():
        raise HTTPException(status_code=404)


@router.get("/componenti", response_class=HTMLResponse, dependencies=[Depends(catalog_only)])
def components(request: Request, c: PageCtx):
    """Catalogo dei componenti: per rivederli tutti insieme."""
    return render(request, "pages/components.html", c, active=None, title="Componenti",
                  sample_notices=notices(c)[:3])  # fmt: skip


@router.get(
    "/componenti/pannello", response_class=HTMLResponse, dependencies=[Depends(catalog_only)]
)
def components_drawer(request: Request, c: PageCtx):
    return render(request, "partials/sample_drawer.html", c)


@router.post("/componenti/prova", response_class=HTMLResponse, dependencies=[Depends(catalog_only)])
def components_action(c: ActionCtx):
    """Azione di prova del catalogo: non cambia nulla, mostra solo il messaggio."""
    return toast(Response(status_code=204), "Messaggio di prova: nessun dato è stato modificato.")


# --- installazione -------------------------------------------------------------------------

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
        "form-action 'self'; base-uri 'none'"
    ),
}

HSTS = "max-age=31536000"


def install(app: FastAPI) -> None:
    from web.routes import (  # qui: le rotte importano gli aiuti di questo modulo
        anomalies,
        automations,
        customers,
        dunning,
        invoices,
        payments,
        replies,
        report,
        schedule,
        settings,
        simulator,
    )

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.include_router(anomalies.router)  # prima di «/fatture/{id}»
    app.include_router(invoices.router)  # prima delle pagine generiche «/{slug}»
    app.include_router(replies.router)  # prima di «/solleciti/{id}/...»
    app.include_router(dunning.router)
    app.include_router(customers.router)
    app.include_router(schedule.router)
    app.include_router(payments.router)
    app.include_router(report.router)
    app.include_router(automations.router)
    app.include_router(settings.router)
    app.include_router(simulator.router)
    app.include_router(router)

    @app.exception_handler(NotLoggedIn)
    def to_login(request: Request, _: NotLoggedIn) -> Response:
        target = f"/accedi?dopo={quote(request.url.path)}"
        if request.headers.get("hx-request"):
            return Response(status_code=204, headers={"HX-Redirect": target})
        return RedirectResponse(target, status_code=303)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if auth.secure_cookies():  # in produzione solo HTTPS: il browser non prova più HTTP
            response.headers.setdefault("Strict-Transport-Security", HSTS)
        if request.url.path.startswith(("/static/", "/health", "/webhooks/")):
            return response
        response.headers.setdefault("Cache-Control", "no-store")
        return response


__all__ = ["install", "working_day"]
