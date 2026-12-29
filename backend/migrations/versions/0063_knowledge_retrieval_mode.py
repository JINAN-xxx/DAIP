"""Persist per knowledge-base retrieval mode (vector, graph, mixed)."""

import sqlalchemy as sa
from alembic import op

revision = '0063_knowledge_retrieval_mode'
down_revision = '0062_unread_run_results'
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    columns = {column['name'] for column in sa.inspect(connection).get_columns('knowledge_bases')}
    if 'retrieval_mode' not in columns:
        op.add_column(
            'knowledge_bases',
            sa.Column('retrieval_mode', sa.String(length=16), nullable=False, server_default='vector'),
        )
    constraints = {
        constraint['name'] for constraint in sa.inspect(connection).get_check_constraints('knowledge_bases')
    }
    if 'ck_knowledge_bases_retrieval_mode' not in constraints:
        op.create_check_constraint(
            'ck_knowledge_bases_retrieval_mode',
            'knowledge_bases',
            "retrieval_mode IN ('vector', 'graph', 'mixed')",
        )


def downgrade() -> None:
    op.drop_constraint('ck_knowledge_bases_retrieval_mode', 'knowledge_bases', type_='check')
    op.drop_column('knowledge_bases', 'retrieval_mode')