"""Record reviews of submitted skill revisions."""

import sqlalchemy as sa
from alembic import op

revision = '0057_skill_market_review'
down_revision = '0056_department_governance'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'skill_market_applications',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('skill_id', sa.Uuid(), sa.ForeignKey('skills.id'), nullable=False),
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('identity_users.id'), nullable=False),
        sa.Column('revision_id', sa.Uuid(), sa.ForeignKey('skill_revisions.id'), nullable=False),
        sa.Column('reason', sa.String(500), nullable=False),
        sa.Column('status', sa.String(12), nullable=False),
        sa.Column('reviewer_id', sa.Uuid(), sa.ForeignKey('identity_users.id')),
        sa.Column('review_note', sa.String(500), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('reviewed_at', sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('pending','approved','rejected','withdrawn')"),
    )
    op.create_index(
        'uq_skill_market_pending',
        'skill_market_applications',
        ['skill_id'],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index('ix_skill_market_application_history', 'skill_market_applications', ['owner_id', 'created_at'])


def downgrade() -> None:
    op.drop_table('skill_market_applications')
