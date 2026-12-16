"""Persist workspace schedules and their execution history."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = '0061_work_schedules'
down_revision = '0060_assistant_skill_sandbox'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'work_schedules',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('identity_users.id'), nullable=False),
        sa.Column('config', JSONB(), nullable=False),
        sa.Column('create_fingerprint', sa.String(64), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('next_run_at', sa.DateTime(timezone=True)),
        sa.Column('available_at', sa.DateTime(timezone=True)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True)),
    )
    op.create_index('ix_work_schedules_owner_id', 'work_schedules', ['owner_id'])
    op.create_index(
        'ix_work_schedule_due',
        'work_schedules',
        ['available_at', 'id'],
        postgresql_where=sa.text('available_at IS NOT NULL'),
    )
    op.create_table(
        'work_schedule_runs',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('schedule_id', sa.Uuid(), sa.ForeignKey('work_schedules.id'), nullable=False),
        sa.Column('scheduled_for', sa.DateTime(timezone=True)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('run_id', sa.Uuid(), sa.ForeignKey('runtime_runs.id')),
        sa.Column('error_message', sa.String(300)),
        sa.CheckConstraint('(run_id IS NOT NULL) <> (error_message IS NOT NULL)', name='ck_work_schedule_run_outcome'),
        sa.UniqueConstraint('schedule_id', 'scheduled_for', name='uq_work_schedule_occurrence'),
    )
    op.create_index('ix_work_schedule_history', 'work_schedule_runs', ['schedule_id', 'created_at'])


def downgrade() -> None:
    op.drop_table('work_schedule_runs')
    op.drop_table('work_schedules')
