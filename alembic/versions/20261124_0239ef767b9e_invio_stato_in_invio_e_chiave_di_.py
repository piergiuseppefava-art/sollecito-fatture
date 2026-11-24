"""invio: stato in invio e chiave di idempotenza dei solleciti

Revision ID: 0239ef767b9e
Revises: b3c1f0a9d2e4
Create Date: 2026-11-24 21:23:27.718542

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0239ef767b9e'
down_revision: Union[str, Sequence[str], None] = 'b3c1f0a9d2e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


STATUS_OLD = ("'draft', 'pending_approval', 'approved', 'sent', 'delivered', 'bounced', "
              "'failed', 'received', 'classified', 'to_review', 'reviewed', 'discarded'")
STATUS_NEW = ("'draft', 'pending_approval', 'approved', 'sending', 'sent', 'delivered', "
              "'bounced', 'failed', 'received', 'classified', 'to_review', 'reviewed', "
              "'discarded'")
EFFECTIVE_MESSAGE = "kind = 'message' AND status IN ('approved', 'done')"


def _replace(table: str, column: str, values: str) -> None:
    op.drop_constraint(op.f(f'ck_{table}_{column}'), table, type_='check')
    op.create_check_constraint(op.f(f'ck_{table}_{column}'), table, f"{column} IN ({values})")


def upgrade() -> None:
    """Upgrade schema."""
    # Messaggio segnato prima della consegna al server di posta: se il processo si
    # interrompe, al giro dopo non si rimanda (lo verifica una persona).
    _replace('messages', 'status', STATUS_NEW)
    # Chiave di idempotenza dei solleciti (RNF-02): una sola azione valida per pratica,
    # livello e giorno.
    op.create_index(
        'uq_dunning_actions_message_per_case_level_day', 'dunning_actions',
        ['tenant_id', 'dunning_case_id', 'level', 'planned_on'], unique=True,
        postgresql_where=sa.text(EFFECTIVE_MESSAGE),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('uq_dunning_actions_message_per_case_level_day', table_name='dunning_actions',
                  postgresql_where=sa.text(EFFECTIVE_MESSAGE))
    op.execute("UPDATE messages SET status = 'draft' WHERE status = 'sending'")
    _replace('messages', 'status', STATUS_OLD)
