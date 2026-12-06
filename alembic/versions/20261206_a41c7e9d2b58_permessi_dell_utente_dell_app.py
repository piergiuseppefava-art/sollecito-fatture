"""Permessi dell'utente dell'app (punto 4 della sicurezza)

Se l'utente `sollecito_app` esiste (lo crea scripts/db/ruolo_app.py), gli dà i permessi sui
dati: lettura e scrittura, ma nel registro `events` solo aggiunta, e nessun permesso sulla
struttura. Se non esiste non fa nulla: lo script li darà quando lo crea.

Revision ID: a41c7e9d2b58
Revises: f2b6a04f616a
Create Date: 2026-12-06
"""

from collections.abc import Sequence

from alembic import op

from app.db import APP_ROLE, APP_ROLE_GRANTS

revision: str = "a41c7e9d2b58"
down_revision: str | Sequence[str] | None = "f2b6a04f616a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(APP_ROLE_GRANTS)


def downgrade() -> None:
    op.execute(f"""
    DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
        REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {APP_ROLE};
        REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {APP_ROLE};
        ALTER DEFAULT PRIVILEGES IN SCHEMA public
            REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM {APP_ROLE};
        ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE USAGE, SELECT ON SEQUENCES FROM {APP_ROLE};
        REVOKE USAGE ON SCHEMA public FROM {APP_ROLE};
    END IF;
    END $$;
    """)
