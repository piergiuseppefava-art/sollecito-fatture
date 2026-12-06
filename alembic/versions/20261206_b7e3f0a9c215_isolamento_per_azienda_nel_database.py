"""Isolamento per azienda nel database (row level security, punto 4 della sicurezza)

Ogni tabella con `tenant_id` mostra e accetta solo le righe dell'azienda comunicata dalla
sessione (`sollecito.tenant_id`, da `app.db.bind_tenant`). Vale per chi non è proprietario
delle tabelle, cioè per l'utente dell'app; il proprietario (migrazioni, test, demo) no.
Restano fuori utenti e sessioni dell'accesso: servono a scoprire l'azienda di chi entra.
La vista dei residui legge con i permessi di chi la usa, così segue le stesse regole.

Revision ID: b7e3f0a9c215
Revises: a41c7e9d2b58
Create Date: 2026-12-06
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b7e3f0a9c215"
down_revision: str | Sequence[str] | None = "a41c7e9d2b58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "allocations", "bank_transactions", "contacts", "customer_bank_accounts", "customers",
    "dunning_action_items", "dunning_actions", "dunning_cases", "events", "holds",
    "import_issues", "installments", "invoices", "messages", "promises",
    "reconciliation_results", "source_files",
)  # fmt: skip
SAME_TENANT = "tenant_id = NULLIF(current_setting('sollecito.tenant_id', true), '')::bigint"


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY per_azienda ON {table} USING ({SAME_TENANT}) "
                   f"WITH CHECK ({SAME_TENANT})")  # fmt: skip
    op.execute("ALTER VIEW v_installment_balance SET (security_invoker = true)")


def downgrade() -> None:
    op.execute("ALTER VIEW v_installment_balance RESET (security_invoker)")
    for table in TABLES:
        op.execute(f"DROP POLICY per_azienda ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
