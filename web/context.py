"""Contesto di ogni richiesta: database, chi è entrato, la sua azienda e la data di lavoro.

La data di lavoro è oggi, o `SOLLECITO_OGGI` (demo su una data simulata).
La sessione del database si apre per la richiesta e si chiude alla fine (`db`): i test la
sostituiscono con quella del database di test (`app.dependency_overrides[db]`).
"""

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.config import TenantConfig, load_tenant_config
from app.db import database_url, get_session
from app.models import Tenant
from web.auth import Login


def db() -> Iterator[Session]:
    session = get_session()
    try:
        yield session
    finally:
        session.close()


def working_day() -> date:
    raw = os.environ.get("SOLLECITO_OGGI")
    return date.fromisoformat(raw) if raw else date.today()


def is_demo() -> bool:
    return os.environ.get("SOLLECITO_DB", "main") == "demo"


def database_name() -> str:
    try:
        return make_url(database_url()).database or "?"
    except RuntimeError:
        return "?"


@dataclass
class Ctx:
    db: Session
    login: Login
    cfg: TenantConfig
    day: date
    demo: bool

    @property
    def tenant(self) -> Tenant:
        return self.login.tenant

    @property
    def user_name(self) -> str:
        return self.login.user.full_name


def make_ctx(session: Session, login: Login) -> Ctx:
    return Ctx(session, login, load_tenant_config(login.tenant.slug), working_day(), is_demo())
