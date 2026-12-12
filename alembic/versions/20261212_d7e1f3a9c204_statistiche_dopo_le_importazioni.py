"""Statistiche dopo le importazioni: funzione sollecito_analyze()

L'utente dell'app non è proprietario delle tabelle: un suo ANALYZE verrebbe saltato con un
semplice avviso. Questa funzione (SECURITY DEFINER, del proprietario) fa ANALYZE su un
elenco fisso di tabelle, quelle scritte dalle importazioni e lette dagli elenchi; l'app può
solo chiamarla. Meno del privilegio MAINTAIN, che permetterebbe anche REINDEX, CLUSTER e
LOCK TABLE. Senza statistiche, subito dopo un'importazione grande, gli elenchi passano da
25 ms a 9 s (terza revisione, blocco 2).

Revision ID: d7e1f3a9c204
Revises: ccdc9160b25f
Create Date: 2026-12-12
"""

from collections.abc import Sequence

from alembic import op

from app.db import APP_ROLE

revision: str = "d7e1f3a9c204"
down_revision: str | Sequence[str] | None = "ccdc9160b25f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("customers", "contacts", "customer_bank_accounts", "source_files", "invoices",
          "installments", "import_issues", "bank_transactions", "allocations",
          "reconciliation_results")  # fmt: skip


def upgrade() -> None:
    statements = "\n".join(f"    ANALYZE public.{t};" for t in TABLES)
    op.execute(f"""
    CREATE FUNCTION sollecito_analyze() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    BEGIN
{statements}
    END $$;
    REVOKE ALL ON FUNCTION sollecito_analyze() FROM PUBLIC;
    """)
    op.execute(f"""
    DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
        GRANT EXECUTE ON FUNCTION sollecito_analyze() TO {APP_ROLE};
    END IF;
    END $$;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION sollecito_analyze()")
