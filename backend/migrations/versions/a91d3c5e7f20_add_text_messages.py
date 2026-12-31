"""add text messages

Revision ID: a91d3c5e7f20
Revises: f8b7b0a32d7d

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a91d3c5e7f20'
down_revision: Union[str, Sequence[str], None] = 'f8b7b0a32d7d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('text_threads',
    sa.Column('conversation_id', sa.Uuid(), nullable=False),
    sa.Column('customer_number', sa.String(), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('reviewed_up_to', sa.Integer(), nullable=True),
    sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], name=op.f('fk_text_threads_conversation_id_conversations')),
    sa.PrimaryKeyConstraint('conversation_id', name=op.f('pk_text_threads'))
    )
    op.create_index(op.f('ix_text_threads_customer_number'), 'text_threads', ['customer_number'], unique=False)
    op.add_column('messages', sa.Column('twilio_id', sa.String(), nullable=True))
    op.create_unique_constraint(op.f('uq_messages_twilio_id'), 'messages', ['twilio_id'])


def downgrade() -> None:
    op.drop_constraint(op.f('uq_messages_twilio_id'), 'messages', type_='unique')
    op.drop_column('messages', 'twilio_id')
    op.drop_index(op.f('ix_text_threads_customer_number'), table_name='text_threads')
    op.drop_table('text_threads')
