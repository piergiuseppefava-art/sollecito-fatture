"""Scadenzario (passo 5 del redesign): calendario del mese, lista a schede, esportazione."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from web.main import PageCtx, render
from web.views import schedule as view

router = APIRouter()


@router.get("/scadenzario", response_class=HTMLResponse)
def schedule_page(request: Request, c: PageCtx):
    data = view.page_context(c, request.query_params)
    response = render(request, "pages/schedule.html", c, active="scadenzario",
                      title="Scadenzario", group="Gestione", **data)  # fmt: skip
    if request.headers.get("hx-trigger") == "schedule-filters":
        response.headers["HX-Push-Url"] = data["f"].url()
    return response


@router.get("/scadenzario/esporta")
def schedule_export(c: PageCtx, request: Request):
    disposition = {"Content-Disposition": 'attachment; filename="scadenzario.csv"'}
    return Response(view.export_csv(c, request.query_params), media_type="text/csv",
                    headers=disposition)  # fmt: skip
