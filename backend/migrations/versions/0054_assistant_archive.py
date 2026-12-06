"""Allow users to archive their assistant conversations."""

import sqlalchemy as sa
from alembic import op

revision = '0054_assistant_archive'
down_revision = '0053_agent_api_conversations'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'assistant_conversations', sa.Column('archived', sa.Boolean(), nullable=False, server_default=sa.false())
    )


def downgrade() -> None:
    op.drop_column('assistant_conversations', 'archived')
