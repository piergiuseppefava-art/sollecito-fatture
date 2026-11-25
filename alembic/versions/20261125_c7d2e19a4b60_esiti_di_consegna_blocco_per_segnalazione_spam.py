"""esiti di consegna: blocco per segnalazione come spam

Revision ID: c7d2e19a4b60
Revises: 3b38cdbe5308
Create Date: 2026-11-25 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c7d2e19a4b60'
down_revision: Union[str, Sequence[str], None] = '3b38cdbe5308'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

HOLD_OLD = "'dispute', 'agreement', 'excluded', 'other', 'payment_claimed', 'under_review'"
HOLD_NEW = HOLD_OLD + ", 'spam_complaint'"


def _replace(values: str) -> None:
    op.drop_constraint(op.f('ck_holds_reason'), 'holds', type_='check')
    op.create_check_constraint(op.f('ck_holds_reason'), 'holds', f"reason IN ({values})")


def upgrade() -> None:
    """Upgrade schema."""
    _replace(HOLD_NEW)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("UPDATE holds SET reason = 'other' WHERE reason = 'spam_complaint'")
    _replace(HOLD_OLD)
