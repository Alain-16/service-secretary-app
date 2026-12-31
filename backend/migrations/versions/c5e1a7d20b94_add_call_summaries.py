"""add call summaries

Revision ID: c5e1a7d20b94
Revises: 8a46fef769c2

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c5e1a7d20b94'
down_revision: Union[str, Sequence[str], None] = '8a46fef769c2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('call_sessions', sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('call_sessions', sa.Column('summary', sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column('call_sessions', 'summary')
    op.drop_column('call_sessions', 'ended_at')
