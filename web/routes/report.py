"""Report e statistiche (passo 6 del redesign): numeri del periodo, grafici, esportazione."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from web.main import PageCtx, render
from web.views import report as view

router = APIRouter()


@router.get("/report", response_class=HTMLResponse)
def report_page(request: Request, c: PageCtx):
    params = request.query_params
    if params.get("scheda") == "stima":
        return render(request, "pages/report.html", c, active="report", title="Stima del valore",
                      group="Analisi", tab="stima", **view.estimate_context(c, params))  # fmt: skip
    data = view.page_context(c, params)
    response = render(request, "pages/report.html", c, active="report",
                      title="Report e statistiche", group="Analisi", tab="andamento",
                      **data)  # fmt: skip
    if request.headers.get("hx-trigger") == "report-filters":
        response.headers["HX-Push-Url"] = data["f"].url()
    return response


@router.get("/report/esporta")
def report_export(c: PageCtx, request: Request):
    disposition = {"Content-Disposition": 'attachment; filename="report.csv"'}
    return Response(view.export_csv(c, request.query_params), media_type="text/csv",
                    headers=disposition)  # fmt: skip
