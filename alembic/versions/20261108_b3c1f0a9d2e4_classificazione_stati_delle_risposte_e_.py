"""classificazione: stati delle risposte e motivi di blocco

Revision ID: b3c1f0a9d2e4
Revises: 9e707a5c1c12
Create Date: 2026-11-08 19:30:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'b3c1f0a9d2e4'
down_revision: Union[str, Sequence[str], None] = '9e707a5c1c12'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

HOLD_OLD = "'dispute', 'agreement', 'excluded', 'other'"
HOLD_NEW = HOLD_OLD + ", 'payment_claimed', 'under_review'"
STATUS_OLD = ("'draft', 'pending_approval', 'approved', 'sent', 'delivered', 'bounced', "
              "'failed', 'received', 'discarded'")
STATUS_NEW = ("'draft', 'pending_approval', 'approved', 'sent', 'delivered', 'bounced', "
              "'failed', 'received', 'classified', 'to_review', 'reviewed', 'discarded'")


def _replace(table: str, column: str, values: str) -> None:
    op.drop_constraint(op.f(f'ck_{table}_{column}'), table, type_='check')
    op.create_check_constraint(op.f(f'ck_{table}_{column}'), table, f"{column} IN ({values})")


def upgrade() -> None:
    """Upgrade schema."""
    _replace('holds', 'reason', HOLD_NEW)
    _replace('messages', 'status', STATUS_NEW)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("UPDATE messages SET status = 'received' "
               "WHERE status IN ('classified', 'to_review', 'reviewed')")
    op.execute("UPDATE holds SET reason = 'other' "
               "WHERE reason IN ('payment_claimed', 'under_review')")
    _replace('messages', 'status', STATUS_OLD)
    _replace('holds', 'reason', HOLD_OLD)
