"""Add opt-in SIAM federation. Preserve all existing local accounts and sessions."""

import sqlalchemy as sa
from alembic import op

revision = '0062_identity_sso'
down_revision = '0061_work_schedules'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('identity_sessions', sa.Column('via_sso', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('identity_departments', sa.Column('idm_id', sa.String(50)))
    op.create_unique_constraint('uq_identity_departments_idm_id', 'identity_departments', ['idm_id'])
    policy = op.create_table(
        'identity_sso_policy',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('mode', sa.String(10), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('auto_sync', sa.Boolean(), nullable=False),
        sa.Column('pending', sa.Boolean(), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True)),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
        sa.Column('cursor_at', sa.DateTime(timezone=True)),
        sa.Column('full_at', sa.DateTime(timezone=True)),
    )
    op.bulk_insert(policy, [{'id': 1, 'mode': 'local', 'version': 1, 'auto_sync': False, 'pending': False}])
    op.create_table(
        'identity_sso_employees',
        sa.Column('uid', sa.String(50), primary_key=True),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('department_id', sa.Uuid(), sa.ForeignKey('identity_departments.id')),
        sa.Column('sort_order', sa.Integer(), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('identity_users.id'), unique=True),
        sa.Column('allow_password', sa.Boolean(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
    )
    op.create_table(
        'identity_sso_sync_runs',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
        sa.Column('full', sa.Boolean(), nullable=False),
        sa.Column('manual', sa.Boolean(), nullable=False),
        sa.Column('organizations', sa.Integer(), nullable=False),
        sa.Column('people', sa.Integer(), nullable=False),
        sa.Column('error', sa.String(200)),
    )
    op.create_index('ix_identity_sso_sync_runs_started_at', 'identity_sso_sync_runs', ['started_at'])


def downgrade() -> None:
    op.drop_table('identity_sso_sync_runs')
    op.drop_table('identity_sso_employees')
    op.drop_table('identity_sso_policy')
    op.drop_column('identity_departments', 'idm_id')
    op.drop_column('identity_sessions', 'via_sso')
