"""Anomalie dei file importati (passo 6d): elenco e «risolta» con la nota, come il comando."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from app.importers.report import resolve_issue
from web.context import Ctx
from web.main import ActionCtx, PageCtx, render
from web.routes.invoices import can_act, form_lists, notify, who
from web.views import anomalies as view

router = APIRouter()


def page(request: Request, c: Ctx) -> HTMLResponse:
    return render(request, "pages/anomalies.html", c, active="fatture",
                  title="Anomalie dei file importati", group="Gestione",
                  **view.page_context(c))  # fmt: skip


@router.get("/fatture/anomalie", response_class=HTMLResponse)
def anomalies_page(request: Request, c: PageCtx):
    return page(request, c)


@router.post("/fatture/anomalie/{issue_id}/risolta", response_class=HTMLResponse)
async def resolve(request: Request, c: ActionCtx, issue_id: int):
    can_act(c)
    note = ((await form_lists(request)).get("nota") or "").strip()[:500]
    try:
        resolve_issue(c.db, c.tenant, issue_id, who(c), note)
        c.db.commit()
    except ValueError as exc:
        c.db.rollback()
        return notify(Response(status_code=204), f"Non fatto: {exc}", "err", False)
    response = page(request, c)
    response.headers.update({"HX-Retarget": "#shell", "HX-Reselect": "#shell",
                             "HX-Reswap": "outerHTML"})  # fmt: skip
    return notify(response, "Anomalia segnata come risolta", changed=False)
