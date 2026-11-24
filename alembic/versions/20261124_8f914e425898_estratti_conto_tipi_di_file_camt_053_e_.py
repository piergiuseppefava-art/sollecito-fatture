"""estratti conto: tipi di file camt.053 e CBI

Revision ID: 8f914e425898
Revises: 0239ef767b9e
Create Date: 2026-11-24 22:17:03.799047

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '8f914e425898'
down_revision: Union[str, Sequence[str], None] = '0239ef767b9e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


KIND_OLD = "'fatturapa_xml', 'invoices_csv', 'customers_csv', 'bank_statement_csv'"
KIND_NEW = KIND_OLD + ", 'bank_statement_camt053', 'bank_statement_cbi'"


def _replace(values: str) -> None:
    op.drop_constraint(op.f('ck_source_files_kind'), 'source_files', type_='check')
    op.create_check_constraint(op.f('ck_source_files_kind'), 'source_files',
                               f"kind IN ({values})")


def upgrade() -> None:
    """Upgrade schema."""
    _replace(KIND_NEW)


def downgrade() -> None:
    """Downgrade schema."""
    _replace(KIND_OLD)
