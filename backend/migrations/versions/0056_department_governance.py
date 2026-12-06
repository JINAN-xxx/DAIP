"""Record assistant reviews, knowledge maintainers, and departmental usage."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0056_department_governance'
down_revision = '0055_work_upload_request'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'assistant_plaza_applications',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('agent_id', sa.Uuid(), sa.ForeignKey('agents.id'), nullable=False),
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('identity_users.id'), nullable=False),
        sa.Column('config', postgresql.JSONB(), nullable=False),
        sa.Column('agent_version', sa.Integer(), nullable=False),
        sa.Column('reason', sa.String(500), nullable=False),
        sa.Column('status', sa.String(12), nullable=False),
        sa.Column('reviewer_id', sa.Uuid(), sa.ForeignKey('identity_users.id')),
        sa.Column('review_note', sa.String(500), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('reviewed_at', sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('pending','approved','rejected','withdrawn')"),
    )
    op.create_index(
        'uq_plaza_pending_agent',
        'assistant_plaza_applications',
        ['agent_id'],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index('ix_plaza_application_history', 'assistant_plaza_applications', ['owner_id', 'created_at'])
    op.add_column(
        'knowledge_grants', sa.Column('can_maintain', sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column('developer_invocations', sa.Column('department_id', sa.Uuid()))
    op.create_index('ix_invocation_department_time', 'developer_invocations', ['department_id', 'created_at'])


def downgrade() -> None:
    op.drop_index('ix_invocation_department_time', table_name='developer_invocations')
    op.drop_column('developer_invocations', 'department_id')
    op.drop_column('knowledge_grants', 'can_maintain')
    op.drop_table('assistant_plaza_applications')
