"""Incassi (passo 5 del redesign): coda da verificare, movimenti, IBAN, estratti conto.

Ogni decisione passa da `app.reconciliation.manual` o `bank_data` con l'autore; dopo l'azione
la pagina si ridisegna con gli stessi filtri (dall'indirizzo in cui si trova chi decide).
"""

from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import QueryParams

from app.reconciliation import manual
from app.reconciliation.bank_data import BankDataError, release_block
from web.context import Ctx
from web.errors import error_text
from web.main import ActionCtx, PageCtx, render
from web.routes.invoices import can_act, form_lists, notify, who
from web.views import payments as view

router = APIRouter()
ERRORS = (manual.ManualError, BankDataError, SQLAlchemyError, ValueError)


def page(request: Request, c: Ctx, params=None) -> HTMLResponse:
    data = view.page_context(c, request.query_params if params is None else params)
    return render(request, "pages/payments.html", c, active="incassi", title="Incassi",
                  group="Gestione", **data)  # fmt: skip


@router.get("/incassi", response_class=HTMLResponse)
def payments_page(request: Request, c: PageCtx):
    return page(request, c)


@router.get("/incassi/{tx_id}/rate", response_class=HTMLResponse)
def payment_lines(request: Request, c: PageCtx, tx_id: int):
    """Rate aperte del cliente scelto, per l'abbinamento a mano di un movimento."""
    raw = request.query_params.get("cliente") or ""
    lines = view.open_lines(c, int(raw)) if raw.isdigit() else None
    return render(request, "partials/payment_lines.html", c, tx_id=tx_id, lines=lines)


async def act(request: Request, c: Ctx, fn) -> Response:
    can_act(c)
    data = await form_lists(request)
    try:
        text = fn(data)
        c.db.commit()
    except ERRORS as exc:
        c.db.rollback()
        return notify(Response(status_code=204), f"Non fatto: {error_text(exc)}", "err", False)
    current = QueryParams(request.headers.get("hx-current-url", "").partition("?")[2])
    response = page(request, c, current)
    response.headers.update({"HX-Retarget": "#shell", "HX-Reselect": "#shell",
                             "HX-Reswap": "outerHTML"})  # fmt: skip
    return notify(response, text)


def ctx(c: Ctx) -> manual.Context:
    return manual.Context.make(c.db, c.tenant, who(c))


@router.post("/incassi/iban/{row_id}/{what}", response_class=HTMLResponse)
async def payment_iban(request: Request, c: ActionCtx, row_id: int, what: str):
    if what not in ("conferma", "rifiuta"):
        raise HTTPException(status_code=404)

    def run(_data):
        row = manual.decide_iban(ctx(c), row_id, what == "conferma")
        return f"IBAN {row.iban} {'confermato' if what == 'conferma' else 'rifiutato'}"

    return await act(request, c, run)


@router.post("/incassi/riconcilia", response_class=HTMLResponse)
async def payment_reconcile(request: Request, c: ActionCtx):
    return await act(request, c, lambda _data: "Riconciliazione: "
                     + view.run_text(view.reconcile_now(c)))  # fmt: skip


@router.post("/incassi/blocchi/{block_id}/sblocca", response_class=HTMLResponse)
async def payment_release(request: Request, c: ActionCtx, block_id: int):
    def run(data):
        release_block(c.db, c.tenant, block_id, who(c), data.get("motivo") or "",
                      data.get("nota") or "", c.day)  # fmt: skip
        return "Estratto sbloccato: il motore e l'invio possono ripartire"

    return await act(request, c, run)


@router.post("/incassi/estratti", response_class=HTMLResponse)
async def payment_statements(request: Request, c: ActionCtx):
    can_act(c)
    form = await request.form(max_files=20, max_part_size=view.MAX_STATEMENT + 1)
    uploads = [u for u in form.getlist("file") if hasattr(u, "read")]
    files = [(u.filename or "estratto.csv", await u.read()) for u in uploads]
    if not files:
        return notify(Response(status_code=204), "Scegli almeno un file", "err", False)
    try:
        until = date.fromisoformat(form["al"]) if form.get("al") else None
        result = view.import_statements(c, files, form.get("conto") or None, until)
        c.db.commit()
    except (view.UploadError, ValueError, SQLAlchemyError) as exc:
        c.db.rollback()
        return notify(Response(status_code=204), f"Non importato: {error_text(exc)}", "err", False)
    current = QueryParams(request.headers.get("hx-current-url", "").partition("?")[2])
    response = page(request, c, current)
    response.headers.update({"HX-Retarget": "#shell", "HX-Reselect": "#shell",
                             "HX-Reswap": "outerHTML"})  # fmt: skip
    problems = result.problems
    text = result.text + (f". {problems[0]}" if problems else "")
    return notify(response, text, "err" if problems and "importat" not in text else "ok")


# per ultima: le rotte qui sopra hanno la precedenza (iban, blocchi)
@router.post("/incassi/{tx_id}/{what}", response_class=HTMLResponse)
async def payment_decision(request: Request, c: ActionCtx, tx_id: int, what: str):
    if what not in ("conferma", "rifiuta", "abbina", "ignora", "annulla"):
        raise HTTPException(status_code=404)

    def run(data):
        reason = (data.get("motivo") or "").strip()
        if what == "conferma":
            done = manual.confirm(ctx(c), tx_id)
            return f"Abbinamento confermato su {len(done)} {'rata' if len(done) == 1 else 'rate'}"
        if what == "abbina":
            done = manual.allocate(ctx(c), tx_id, view.allocation_targets(c, tx_id, data))
            return f"Incasso abbinato a {len(done)} {'rata' if len(done) == 1 else 'rate'}"
        if not reason:
            raise manual.ManualError("serve il motivo")
        if what == "rifiuta":
            manual.reject(ctx(c), tx_id, reason)
            return "Proposta rifiutata: il movimento resta da abbinare a mano"
        if what == "ignora":
            manual.ignore(ctx(c), tx_id, reason)
            return "Movimento segnato come non pertinente alle fatture"
        manual.cancel(ctx(c), tx_id, reason)
        return "Abbinamento annullato: il movimento torna da verificare"

    return await act(request, c, run)
