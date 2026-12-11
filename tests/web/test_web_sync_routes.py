"""Nessuna route async: le query al database sono sincrone e in una route async fermerebbero
il ciclo degli eventi, cioè tutte le altre richieste (seconda revisione, 2026-12-11).

Le route sono funzioni normali, che FastAPI esegue in un thread. Restano async solo le
dipendenze che leggono il corpo della richiesta (`action_ctx`, `uploads`), senza database.
"""

import importlib
import inspect
import pkgutil

from fastapi.routing import APIRoute

import web.routes
from app.api import main as api
from web import main as web_main


def all_routes() -> list[APIRoute]:
    modules = [web_main] + [importlib.import_module(f"web.routes.{m.name}")
                            for m in pkgutil.iter_modules(web.routes.__path__)]  # fmt: skip
    routers = [api.app.router] + [m.router for m in modules if hasattr(m, "router")]
    return [r for router in routers for r in router.routes if isinstance(r, APIRoute)]


def test_nessuna_route_async():
    routes = all_routes()
    assert len(routes) > 50
    async_routes = [r.path for r in routes if inspect.iscoroutinefunction(r.endpoint)]
    assert async_routes == []
