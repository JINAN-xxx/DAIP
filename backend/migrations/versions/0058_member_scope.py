"""Make existing member scopes explicit and retire notice switch grants."""

import json

import sqlalchemy as sa
from alembic import op

revision = '0058_member_scope'
down_revision = '0057_skill_market_review'
branch_labels = None
depends_on = None

READ = 'system:users:read'
OWN = 'system:users:department_members'
TREE = 'system:users:department_members_tree'
ALL = 'system:users:department_members_all'


def _rewrite(*, upgrade: bool) -> None:
    connection = op.get_bind()
    connection.exec_driver_sql('LOCK TABLE identity_roles IN SHARE ROW EXCLUSIVE MODE')
    roles = connection.execute(sa.text('SELECT id, permissions FROM identity_roles')).mappings().all()
    for role in roles:
        previous = set(role['permissions'])
        codes = {code for code in previous if not code.startswith('system:notice_settings:')}
        if upgrade and READ in codes:
            if TREE in codes:
                codes.discard(OWN)
            elif OWN not in codes:
                codes.add(ALL)
        if not upgrade:
            if READ in codes and not codes.intersection({OWN, TREE, ALL}):
                raise RuntimeError('A role without member scope would gain global access after downgrade.')
            codes.discard(ALL)
        if codes != previous:
            connection.execute(
                sa.text(
                    'UPDATE identity_roles SET permissions=CAST(:permissions AS json), '
                    'version=version+1, updated_at=now() WHERE id=:id'
                ),
                {'id': role['id'], 'permissions': json.dumps(sorted(codes))},
            )


def upgrade() -> None:
    _rewrite(upgrade=True)


def downgrade() -> None:
    _rewrite(upgrade=False)
