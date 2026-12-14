"""Allow assistant runs to use the same sandbox lease table as workspace runs."""

import sqlalchemy as sa
from alembic import op

revision = '0060_assistant_skill_sandbox'
down_revision = '0059_department_usage_scope'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column('work_sandbox_leases', 'task_id', existing_type=sa.Uuid(), nullable=True)


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM work_sandbox_leases WHERE task_id IS NULL AND status <> 'closed')")
    ):
        raise RuntimeError('Reclaim the active assistant sandboxes before downgrading')
    op.execute('DELETE FROM work_sandbox_leases WHERE task_id IS NULL')
    op.alter_column('work_sandbox_leases', 'task_id', existing_type=sa.Uuid(), nullable=False)
