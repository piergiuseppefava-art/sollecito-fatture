"""Pagine e azioni delle fatture (passo 3 del redesign).

Il dettaglio si apre nel pannello laterale (richiesta htmx con destinazione `#drawer`) o a
pagina intera (`/fatture/N`): stesso contenuto, `partials/invoice_detail.html`. Le azioni
(nota, contestazione) rispondono con il pannello o la pagina aggiornati e l'evento
`invoices-changed`, che fa ricaricare l'elenco sotto il pannello.
"""

import json
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MultiDict

from app.customer_admin import AdminError, add_invoice_note
from app.dunning.engine import DunningError
from app.dunning.manual import dispute_invoice, undo_dispute
from app.importers import archive
from app.models import SourceFile
from app.reporting.invoice_detail import get_invoice, invoice_detail
from app.reporting.invoices import invoice_rows
from web.context import Ctx
from web.errors import error_text
from web.main import ActionCtx, PageCtx, render
from web.views import invoices as view

router = APIRouter()


def notify(response: Response, text: str, kind: str = "ok", changed: bool = True) -> Response:
    events: dict = {"toast": {"kind": kind, "text": text}}
    if changed:
        events["invoices-changed"] = True
    response.headers["HX-Trigger"] = json.dumps(events)
    return response


async def form_lists(request: Request) -> MultiDict:
    body = (await request.body()).decode("utf-8", errors="replace")
    return MultiDict([(k, v) for k, vs in parse_qs(body, keep_blank_values=True).items()
                      for v in vs])  # fmt: skip


def can_act(c: Ctx) -> None:
    if not c.login.can_act:
        raise HTTPException(status_code=403, detail="Il tuo ruolo è di sola lettura.")


def who(c: Ctx) -> str:
    return c.login.user.email


# --- elenco ---------------------------------------------------------------------------------


@router.get("/fatture", response_class=HTMLResponse)
def invoice_list(request: Request, c: PageCtx):
    data = view.list_context(c, request.query_params)
    page = render(request, "pages/invoices.html", c, active="fatture", title="Fatture",
                  group="Gestione", **data)  # fmt: skip
    if request.headers.get("hx-trigger") == "invoice-filters":
        page.headers["HX-Push-Url"] = data["f"].url()  # senza i campi vuoti del modulo
    return page


@router.get("/fatture/esporta")
def invoice_export(request: Request, c: PageCtx):
    rows = view.export_rows(c, request.query_params)
    name = f"fatture-{c.cfg.slug}-{c.day:%Y%m%d}.csv"
    return Response(view.export_csv(rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})  # fmt: skip


@router.post("/fatture/contestazione", response_class=HTMLResponse)
async def invoice_bulk_dispute(request: Request, c: ActionCtx):
    can_act(c)
    data = await form_lists(request)
    note = (data.get("nota") or "").strip()
    ids = {int(x) for x in data.getlist("id") if x.isdigit()}
    if not ids:
        return notify(Response(status_code=204), "Nessuna fattura selezionata", "err", False)
    if not note:
        return notify(Response(status_code=204), "Scrivi il motivo della contestazione", "err",
                      False)  # fmt: skip
    rows = {r.invoice_id: r for r in invoice_rows(c.db, c.cfg, c.tenant.id, c.day)}
    done = skipped = 0
    try:
        for invoice_id in sorted(ids):
            row = rows.get(invoice_id)
            invoice = get_invoice(c.db, c.tenant.id, invoice_id)
            if invoice is None or row is None or not row.is_open:
                skipped += 1
                continue
            if dispute_invoice(c.db, c.tenant, invoice, who(c), note, on=c.day) is None:
                skipped += 1
            else:
                done += 1
        c.db.commit()
    except (DunningError, SQLAlchemyError) as exc:
        c.db.rollback()
        return notify(Response(status_code=204), f"Non fatto: {error_text(exc)}", "err", False)
    text = f"Contestate: {done}" + (f"; saltate {skipped} (pagate o già contestate)"
                                    if skipped else "")  # fmt: skip
    return notify(Response(status_code=204), text)


# --- importazione ---------------------------------------------------------------------------


@router.get("/fatture/importa", response_class=HTMLResponse)
def invoice_import_form(request: Request, c: PageCtx):
    return render(request, "partials/invoice_import.html", c, summary=None)


@router.post("/fatture/importa", response_class=HTMLResponse)
async def invoice_import(request: Request, c: ActionCtx):
    can_act(c)
    form = await request.form(max_files=view.MAX_FILES, max_part_size=view.MAX_FILE + 1)
    uploads = [u for u in form.getlist("file") if hasattr(u, "read")]
    files = [(u.filename or "file", await u.read()) for u in uploads]
    if not files:
        return notify(Response(status_code=204), "Scegli almeno un file", "err", False)
    try:
        summary = view.import_uploaded(c, files)
    except view.UploadError as exc:
        return notify(Response(status_code=204), f"Non importato: {error_text(exc)}", "err", False)
    except SQLAlchemyError as exc:
        c.db.rollback()
        return notify(Response(status_code=204), f"Non importato: {error_text(exc)}", "err", False)
    page = render(request, "partials/invoice_import.html", c, summary=summary)
    return notify(page, summary.text, "err" if summary.rejected and not summary.imported else "ok")


# --- dettaglio ------------------------------------------------------------------------------


def detail(request: Request, c: Ctx, invoice_id: int, name: str, mode: str) -> HTMLResponse:
    d = invoice_detail(c.db, c.cfg, c.tenant.id, invoice_id, c.day)
    if d is None:
        raise HTTPException(status_code=404, detail="Fattura non trovata.")
    return render(request, name, c, d=d, mode=mode, active="fatture", group="Gestione",
                  title=f"Fattura {d.row.number}")  # fmt: skip


@router.get("/fatture/{invoice_id}", response_class=HTMLResponse)
def invoice_page(request: Request, c: PageCtx, invoice_id: int):
    if request.headers.get("hx-target") == "drawer":
        return detail(request, c, invoice_id, "partials/invoice_drawer.html", "pannello")
    return detail(request, c, invoice_id, "pages/invoice.html", "pagina")


@router.get("/fatture/{invoice_id}/documento")
def invoice_document(c: PageCtx, invoice_id: int):
    invoice = get_invoice(c.db, c.tenant.id, invoice_id)
    source = c.db.get(SourceFile, invoice.source_file_id) if invoice and invoice.source_file_id \
        else None  # fmt: skip
    path = archive.find(c.cfg.slug, source.sha256) if source and source.tenant_id == c.tenant.id \
        else None  # fmt: skip
    if path is None:
        raise HTTPException(status_code=404, detail="Il file originale non è disponibile.")
    # Sempre da scaricare, mai da aprire nel browser: un XML può contenere di tutto.
    return FileResponse(path, media_type="application/octet-stream",
                        filename=view.safe_name(source.filename))  # fmt: skip


async def detail_action(request: Request, c: Ctx, invoice_id: int, fn) -> Response:
    can_act(c)
    data = await form_lists(request)
    invoice = get_invoice(c.db, c.tenant.id, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Fattura non trovata.")
    try:
        text = fn(invoice, (data.get("testo") or "").strip())
        c.db.commit()
    except (AdminError, DunningError, SQLAlchemyError) as exc:
        c.db.rollback()
        return notify(Response(status_code=204), f"Non fatto: {error_text(exc)}", "err", False)
    # Si aggiorna tutto il pannello (o tutta la pagina): anche lo stato nell'intestazione.
    if data.get("vista") == "pagina":
        page = detail(request, c, invoice_id, "pages/invoice.html", "pagina")
        page.headers.update({"HX-Retarget": "#shell", "HX-Reselect": "#shell",
                             "HX-Reswap": "outerHTML"})  # fmt: skip
    else:
        page = detail(request, c, invoice_id, "partials/invoice_drawer.html", "pannello")
        page.headers.update({"HX-Retarget": "#drawer", "HX-Reswap": "innerHTML"})
    return notify(page, text)


@router.post("/fatture/{invoice_id}/nota", response_class=HTMLResponse)
async def invoice_note(request: Request, c: ActionCtx, invoice_id: int):
    def run(invoice, text):
        add_invoice_note(c.db, c.tenant, invoice, who(c), text)
        return "Nota aggiunta"

    return await detail_action(request, c, invoice_id, run)


@router.post("/fatture/{invoice_id}/contesta", response_class=HTMLResponse)
async def invoice_dispute(request: Request, c: ActionCtx, invoice_id: int):
    def run(invoice, text):
        if dispute_invoice(c.db, c.tenant, invoice, who(c), text, on=c.day) is None:
            return "La fattura era già contestata"
        return "Fattura contestata: niente solleciti finché la contestazione resta"

    return await detail_action(request, c, invoice_id, run)


@router.post("/fatture/{invoice_id}/togli-contestazione", response_class=HTMLResponse)
async def invoice_undo_dispute(request: Request, c: ActionCtx, invoice_id: int):
    def run(invoice, _text):
        n = undo_dispute(c.db, c.tenant, invoice, who(c), on=c.day)
        return "Contestazione tolta: i solleciti riprendono" if n else "Non era contestata"

    return await detail_action(request, c, invoice_id, run)
