"""Keep a stable request identity for work attachment retries."""

import sqlalchemy as sa
from alembic import op

revision = '0055_work_upload_request'
down_revision = '0054_assistant_archive'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('work_inputs', sa.Column('upload_request_id', sa.Uuid()))
    op.create_unique_constraint('uq_work_input_upload', 'work_inputs', ['task_id', 'upload_request_id'])


def downgrade() -> None:
    op.drop_constraint('uq_work_input_upload', 'work_inputs', type_='unique')
    op.drop_column('work_inputs', 'upload_request_id')
