"""Track new conversation replies and workspace outcomes until viewed."""

import sqlalchemy as sa
from alembic import op

revision = '0062_unread_run_results'
down_revision = '0061_work_schedules'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('runtime_runs', sa.Column('unread_result', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index(
        'ix_runtime_runs_unread',
        'runtime_runs',
        ['owner_id', 'resource_type'],
        postgresql_where=sa.text('unread_result IS TRUE'),
    )


def downgrade() -> None:
    op.drop_index('ix_runtime_runs_unread', table_name='runtime_runs')
    op.drop_column('runtime_runs', 'unread_result')
