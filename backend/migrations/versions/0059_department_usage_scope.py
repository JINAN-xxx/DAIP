"""Keep the effective department usage scope of roles with both legacy choices."""

import json

import sqlalchemy as sa
from alembic import op

revision = '0059_department_usage_scope'
down_revision = '0058_member_scope'
branch_labels = None
depends_on = None

OWN = 'platform:usage:department_usage'
TREE = 'platform:usage:department_usage_tree'


def upgrade() -> None:
    connection = op.get_bind()
    connection.exec_driver_sql('LOCK TABLE identity_roles IN SHARE ROW EXCLUSIVE MODE')
    roles = connection.execute(sa.text('SELECT id, permissions FROM identity_roles')).mappings().all()
    for role in roles:
        permissions = role['permissions']
        if OWN in permissions and TREE in permissions:
            connection.execute(
                sa.text(
                    'UPDATE identity_roles SET permissions=CAST(:permissions AS json), '
                    'version=version+1, updated_at=now() WHERE id=:id'
                ),
                {'id': role['id'], 'permissions': json.dumps([code for code in permissions if code != OWN])},
            )


def downgrade() -> None:
    # A single scope is valid and has the same effect in the previous release.
    pass
