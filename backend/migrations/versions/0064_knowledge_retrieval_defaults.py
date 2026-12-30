"""Persist platform-level retrieval defaults."""

import sqlalchemy as sa
from alembic import op

revision = '0064_retrieval_defaults'
down_revision = '0063_knowledge_retrieval_mode'
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    columns = {column['name'] for column in sa.inspect(connection).get_columns('knowledge_defaults')}
    if 'retrieval_top_k' not in columns:
        op.add_column(
            'knowledge_defaults',
            sa.Column('retrieval_top_k', sa.Integer(), nullable=False, server_default='8'),
        )
    if 'similarity_threshold' not in columns:
        op.add_column(
            'knowledge_defaults',
            sa.Column('similarity_threshold', sa.Float(), nullable=False, server_default=sa.text('0')),
        )
    if 'rerank_score_floor' not in columns:
        op.add_column(
            'knowledge_defaults',
            sa.Column('rerank_score_floor', sa.Float(), nullable=False, server_default=sa.text('0.5')),
        )


def downgrade() -> None:
    op.drop_column('knowledge_defaults', 'rerank_score_floor')
    op.drop_column('knowledge_defaults', 'similarity_threshold')
    op.drop_column('knowledge_defaults', 'retrieval_top_k')