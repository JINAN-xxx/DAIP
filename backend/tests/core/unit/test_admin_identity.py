from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tests.core.permission_support import grants
from zhiheng.modules.identity import public
from zhiheng.modules.identity.admin_contracts import RoleCreate
from zhiheng.modules.identity.orm import IdentitySession, IdentityUser
from zhiheng.modules.identity.schema import schema_tables
from zhiheng.shared.errors import AppError
from zhiheng.shared.permission_policy import DEPARTMENT_USAGE_SCOPE_CODES, MEMBER_SCOPE_CODES
from zhiheng.shared.principal import Principal

USER_READ = grants('system:users')
ROLE_MANAGER = grants('system:roles', 'create', 'update', 'delete', 'toggle', 'grant')
USER_MANAGER = grants('system:users', 'create', 'update', 'delete', 'toggle', 'assign_roles', 'reset_password')
MODEL_READ = grants('platform:models', 'config_read')
MODEL_WRITE = grants('platform:models', 'config_read', 'create', 'update', 'delete', 'toggle')
AI_PERMISSION_CODES = (
    MODEL_WRITE
    | grants('platform:models', 'test')
    | grants('ai:rates', 'create')
    | grants('ai:storage', 'configure', 'maintain', 'acl', 'transfer', 'delete', 'parse')
    | grants('ai:credits', 'adjust', 'configure', 'reconcile')
)


def test_admin_service_is_public() -> None:
    assert hasattr(public, 'IdentityAdminService'), 'identity must expose real admin use cases'


def test_role_create_defaults_to_unique_uuid4_codes() -> None:
    codes = [RoleCreate.model_validate({'name': 'Generated role'}).code for _ in range(2)]
    assert len(set(codes)) == 2
    assert all(len(code) == 37 and code.startswith('role_') and UUID(hex=code[5:]).version == 4 for code in codes)


@pytest_asyncio.fixture
async def context() -> AsyncIterator[tuple[AsyncSession, object, object, Principal]]:
    assert hasattr(public, 'IdentityAdminService'), 'identity admin service is not implemented'
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as connection:
        for table in schema_tables():
            await connection.run_sync(table.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    identity = public.IdentityService()
    admin = public.IdentityAdminService(identity)
    async with factory() as session:
        principal = await identity.create_user(session, username='root', password='a-long-test-password', is_admin=True)
        await session.commit()
        yield session, identity, admin, principal
    await engine.dispose()


async def test_roles_apply_to_existing_sessions_and_disabled_roles_stop_authorizing(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, identity, admin, root = context
    role = await admin.create(
        session,
        root,
        'roles',
        {
            'code': 'reader',
            'name': 'Reader',
            'permissions': sorted(USER_READ),
        },
    )
    user = await admin.create(
        session,
        root,
        'users',
        {
            'username': 'reader',
            'password': 'a-long-test-password',
            'role_ids': [role['id']],
        },
    )
    principal, token = await identity.login(session, username='reader', password='a-long-test-password')
    assert principal.permissions == USER_READ
    await admin.update(session, root, 'roles', role['id'], {'is_active': False}, expected_version=1)
    current = await identity.authenticate(session, token)
    assert current.permissions == frozenset()
    assert (await identity.principal_for_user(session, user['id'])).permissions == frozenset()


async def test_users_are_versioned_and_deleted_without_destroying_identity(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, identity, admin, root = context
    user = await admin.create(
        session,
        root,
        'users',
        {
            'username': 'member',
            'password': 'a-long-test-password',
            'display_name': '成员',
        },
    )
    _, token = await identity.login(session, username='member', password='a-long-test-password')
    updated = await admin.update(session, root, 'users', user['id'], {'display_name': '新成员'}, expected_version=1)
    assert updated['version'] == 2
    with pytest.raises(AppError) as stale:
        await admin.update(session, root, 'users', user['id'], {'display_name': '覆盖'}, expected_version=1)
    assert stale.value.status_code == 409
    await admin.delete(session, root, 'users', user['id'], expected_version=2)
    assert await session.get(IdentityUser, user['id']) is not None
    with pytest.raises(AppError) as revoked:
        await identity.authenticate(session, token)
    assert revoked.value.status_code == 401
    assert (await admin.list(session, root, 'users'))['total'] == 1
    assert user['id'] in await identity.matching_user_ids(session, search='member')


async def test_self_disable_delete_and_admin_demotion_are_rejected(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, _, admin, root = context
    for fields in ({'is_active': False}, {'is_admin': False}):
        with pytest.raises(AppError) as protected:
            await admin.update(session, root, 'users', root.id, fields, expected_version=1)
        assert protected.value.status_code == 409
    with pytest.raises(AppError):
        await admin.delete(session, root, 'users', root.id, expected_version=1)


async def test_non_admin_cannot_grant_higher_permissions_or_manage_super_admin(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, identity, admin, root = context
    role = await admin.create(
        session,
        root,
        'roles',
        {
            'code': 'manager',
            'name': 'Manager',
            'permissions': sorted(USER_MANAGER | ROLE_MANAGER),
        },
    )
    user = await admin.create(
        session,
        root,
        'users',
        {
            'username': 'manager',
            'password': 'a-long-test-password',
            'role_ids': [role['id']],
        },
    )
    manager = await identity.principal_for_user(session, user['id'])
    with pytest.raises(AppError) as escalation:
        await admin.create(
            session,
            manager,
            'roles',
            {
                'code': 'escalation',
                'name': 'Escalation',
                'permissions': sorted(grants('system:logs')),
            },
        )
    assert escalation.value.status_code == 403
    with pytest.raises(AppError):
        await admin.update(session, manager, 'users', root.id, {'display_name': 'hijacked'}, expected_version=1)
    with pytest.raises(AppError):
        await admin.create(
            session,
            manager,
            'users',
            {
                'username': 'superuser',
                'password': 'a-long-test-password',
                'is_admin': True,
            },
        )


async def test_department_cycles_and_occupied_resources_are_protected(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, _, admin, root = context
    department = await admin.create(session, root, 'departments', {'name': '总部'})
    child = await admin.create(session, root, 'departments', {'name': '分部', 'parent_id': department['id']})
    with pytest.raises(AppError):
        await admin.update(
            session, root, 'departments', department['id'], {'parent_id': child['id']}, expected_version=1
        )
    with pytest.raises(AppError):
        await admin.delete(session, root, 'departments', department['id'], expected_version=1)
    await admin.create(
        session,
        root,
        'users',
        {
            'username': 'employee',
            'password': 'a-long-test-password',
            'department_id': child['id'],
        },
    )
    for kind, identifier in [('departments', child['id'])]:
        with pytest.raises(AppError) as occupied:
            await admin.delete(session, root, kind, identifier, expected_version=1)
        assert occupied.value.status_code == 409


async def test_password_reset_revokes_sessions_and_dto_never_contains_password(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, identity, admin, root = context
    user = await admin.create(session, root, 'users', {'username': 'member', 'password': 'a-long-test-password'})
    _, token = await identity.login(session, username='member', password='a-long-test-password')
    result = await admin.reset_password(session, root, user['id'], 'a-new-test-password', expected_version=1)
    assert 'password' not in str(result) and 'hash' not in str(result)
    with pytest.raises(AppError):
        await identity.authenticate(session, token)
    await identity.login(session, username='member', password='a-new-test-password')


async def test_sessions_expose_only_public_ids_and_current_session_cannot_be_kicked(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, identity, admin, root = context
    _, token = await identity.login(session, username='root', password='a-long-test-password')
    listing = await admin.list_sessions(session, root, current_token=token)
    current = listing['items'][0]
    assert current['is_current'] is True
    assert isinstance(current['session_id'], UUID)
    assert token not in str(listing) and identity._hash_token(token) not in str(listing)
    with pytest.raises(AppError):
        await admin.revoke_session(session, root, current['session_id'], current_token=token, expected_version=1)
    _, other_token = await identity.login(session, username='root', password='a-long-test-password')
    other = next(
        row for row in (await admin.list_sessions(session, root, current_token=token))['items'] if not row['is_current']
    )
    await admin.revoke_session(session, root, other['session_id'], current_token=token, expected_version=1)
    with pytest.raises(AppError):
        await identity.authenticate(session, other_token)


async def test_retired_resources_and_permission_catalog(context: tuple[AsyncSession, Any, Any, Principal]) -> None:
    session, _, admin, root = context
    for kind in ['posts', 'menus']:
        with pytest.raises(AppError) as retired:
            await admin.create(session, root, kind, {'name': 'retired'})
        assert retired.value.status_code == 404
    with pytest.raises(AppError):
        await admin.create(session, root, 'roles', {'name': 'bad', 'permissions': ['system:root:write']})
    catalog = public.permission_catalog()
    codes = {item['code'] for item in catalog}
    assert len(catalog) == len(codes)
    assert codes >= USER_MANAGER | ROLE_MANAGER | AI_PERMISSION_CODES
    assert not any(code.endswith(':write') or code == 'ai:skills:write' for code in codes)
    assert not any(code.startswith(('system:posts:', 'system:menus:', 'system:dictionaries:')) for code in codes)
    assert {item['namespace'] for item in catalog} == {'system', 'ai', 'platform'}
    assert all(item['label'] and item['group'] for item in catalog)
    for item in catalog:
        if item['kind'] == 'action':
            assert item['parent'] == item['module'] + ':enabled'
            assert item['parent'] in codes


async def test_roles_can_create_and_update_with_the_full_permission_catalog(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, _, admin, root = context
    catalog = {item['code'] for item in public.permission_catalog()}
    permissions = sorted(
        catalog.difference(MEMBER_SCOPE_CODES, DEPARTMENT_USAGE_SCOPE_CODES)
        | {'system:users:department_members_all', 'platform:usage:department_usage_tree'}
    )
    role = await admin.create(
        session, root, 'roles', {'code': 'all-permissions', 'name': 'All permissions', 'permissions': permissions}
    )
    assert role['permissions'] == permissions
    updated = await admin.update(session, root, 'roles', role['id'], {'permissions': permissions}, expected_version=1)
    assert updated['permissions'] == permissions


@pytest.mark.parametrize('revoke', ['disable_role', 'remove_permissions', 'remove_membership'])
async def test_ai_role_grants_and_revocations_refresh_existing_sessions(
    context: tuple[AsyncSession, Any, Any, Principal],
    revoke: str,
) -> None:
    session, identity, admin, root = context
    role = await admin.create(session, root, 'roles', {'code': 'ai-operator', 'name': 'AI operator'})
    user = await admin.create(
        session,
        root,
        'users',
        {'username': 'ai-operator', 'password': 'a-long-test-password', 'role_ids': [role['id']]},
    )
    before, token = await identity.login(session, username='ai-operator', password='a-long-test-password')
    assert before.permissions == frozenset()
    await admin.update(
        session, root, 'roles', role['id'], {'permissions': sorted(AI_PERMISSION_CODES)}, expected_version=1
    )
    current = await identity.authenticate(session, token)
    assert current.permissions == AI_PERMISSION_CODES
    assert current.is_admin is False
    assert (await identity.principal_for_user(session, user['id'])).permissions == AI_PERMISSION_CODES
    if revoke == 'remove_membership':
        await admin.update(session, root, 'users', user['id'], {'role_ids': []}, expected_version=1)
    else:
        changes = {'is_active': False} if revoke == 'disable_role' else {'permissions': []}
        await admin.update(session, root, 'roles', role['id'], changes, expected_version=2)
    assert (await identity.authenticate(session, token)).permissions == frozenset()
    assert (await identity.principal_for_user(session, user['id'])).permissions == frozenset()


async def test_delegated_ai_grants_require_held_permissions_and_cannot_elevate_self(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, identity, admin, root = context
    held = ROLE_MANAGER | USER_MANAGER | MODEL_READ
    manager_role = await admin.create(
        session, root, 'roles', {'code': 'ai-manager', 'name': 'AI manager', 'permissions': sorted(held)}
    )
    user = await admin.create(
        session,
        root,
        'users',
        {'username': 'ai-manager', 'password': 'a-long-test-password', 'role_ids': [manager_role['id']]},
    )
    manager = await identity.principal_for_user(session, user['id'])
    granted = await admin.create(
        session,
        manager,
        'roles',
        {'code': 'ai-reader', 'name': 'AI reader', 'permissions': sorted(MODEL_READ)},
    )
    assert granted['permissions'] == sorted(MODEL_READ)
    powerful = await admin.create(
        session, root, 'roles', {'code': 'ai-writer', 'name': 'AI writer', 'permissions': sorted(MODEL_WRITE)}
    )
    with pytest.raises(AppError) as grant:
        await admin.create(
            session,
            manager,
            'roles',
            {'code': 'forbidden', 'name': 'Forbidden', 'permissions': sorted(MODEL_WRITE)},
        )
    assert grant.value.status_code == 403
    with pytest.raises(AppError) as elevate_role:
        await admin.update(
            session,
            manager,
            'roles',
            manager_role['id'],
            {'permissions': sorted(held | MODEL_WRITE)},
            expected_version=1,
        )
    assert elevate_role.value.status_code == 403
    with pytest.raises(AppError) as elevate_user:
        await admin.update(
            session,
            manager,
            'users',
            user['id'],
            {'role_ids': [manager_role['id'], powerful['id']]},
            expected_version=1,
        )
    assert elevate_user.value.status_code == 403
    assert (await identity.principal_for_user(session, user['id'])).permissions == frozenset(held)


async def test_ai_permissions_cannot_access_system_administration(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, _, admin, root = context
    operator = Principal(root.id, 'ai-operator', False, AI_PERMISSION_CODES)
    with pytest.raises(AppError) as listing:
        await admin.list(session, operator, 'roles')
    assert listing.value.status_code == 403


async def test_read_permission_is_required_independently_from_write(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, _, admin, root = context
    member = Principal(root.id, root.username, False, frozenset({'system:users:enabled', 'system:users:update'}))
    with pytest.raises(AppError) as forbidden:
        await admin.list(session, member, 'users')
    assert forbidden.value.status_code == 403


async def test_user_options_prevent_role_escalation(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, _, admin, root = context
    await admin.create(
        session, root, 'roles', {'code': 'powerful', 'name': '高权', 'permissions': sorted(ROLE_MANAGER)}
    )
    member = Principal(root.id, root.username, False, USER_READ)
    options = await admin.user_options(session, member)
    assert options['roles'] == []


async def test_password_reset_cannot_take_over_more_powerful_regular_user(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, _identity, admin, root = context
    role = await admin.create(
        session,
        root,
        'roles',
        {
            'code': 'audit',
            'name': '审计',
            'permissions': sorted(grants('system:logs')),
        },
    )
    user = await admin.create(
        session,
        root,
        'users',
        {
            'username': 'auditor',
            'password': 'a-long-test-password',
            'role_ids': [role['id']],
        },
    )
    manager = Principal(root.id, 'delegated', False, frozenset({'system:users:enabled', 'system:users:update'}))
    with pytest.raises(AppError) as forbidden:
        await admin.reset_password(session, manager, user['id'], 'takeover-password', expected_version=1)
    assert forbidden.value.status_code == 403


def test_http_router_is_available() -> None:
    import importlib.util

    assert importlib.util.find_spec('zhiheng.api.console.admin_identity') is not None


async def test_principal_refresh_does_not_trust_cached_enabled_user(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, identity, admin, root = context
    user = await admin.create(session, root, 'users', {'username': 'cached', 'password': 'a-long-test-password'})
    cached_row = await session.get(IdentityUser, user['id'])
    await session.execute(
        update(IdentityUser)
        .where(IdentityUser.id == user['id'])
        .values(is_active=False)
        .execution_options(synchronize_session=False)
    )
    assert cached_row.is_active is True
    with pytest.raises(AppError):
        await identity.principal_for_user(session, user['id'])


@pytest.mark.parametrize('is_admin', [False, True])
async def test_profile_update_with_unchanged_admin_flag_preserves_session(
    context: tuple[AsyncSession, Any, Any, Principal],
    is_admin: bool,
) -> None:
    session, identity, admin, root = context
    if is_admin:
        identifier, username = root.id, root.username
    else:
        user = await admin.create(session, root, 'users', {'username': 'member', 'password': 'a-long-test-password'})
        identifier, username = user['id'], user['username']
    _, token = await identity.login(session, username=username, password='a-long-test-password')
    updated = await admin.update(
        session,
        root,
        'users',
        identifier,
        {'display_name': 'updated profile', 'is_active': True, 'is_admin': is_admin},
        expected_version=1,
    )
    assert updated['version'] == 2
    assert (await identity.authenticate(session, token)).id == identifier
    assert (
        await session.scalar(
            select(IdentitySession.id).where(
                IdentitySession.token_hash == identity._hash_token(token),
            )
        )
        is not None
    )


@pytest.mark.parametrize('mutation', ['promote', 'demote', 'disable'])
async def test_actual_admin_flag_change_or_deactivation_revokes_session(
    context: tuple[AsyncSession, Any, Any, Principal],
    mutation: str,
) -> None:
    session, identity, admin, root = context
    user = await admin.create(
        session,
        root,
        'users',
        {
            'username': 'member',
            'password': 'a-long-test-password',
            'is_admin': mutation == 'demote',
        },
    )
    _, token = await identity.login(session, username='member', password='a-long-test-password')
    fields = {'is_active': False} if mutation == 'disable' else {'is_admin': mutation == 'promote'}
    await admin.update(session, root, 'users', user['id'], fields, expected_version=1)
    assert (
        await session.scalar(
            select(IdentitySession.id).where(
                IdentitySession.token_hash == identity._hash_token(token),
            )
        )
        is None
    )
    with pytest.raises(AppError) as revoked:
        await identity.authenticate(session, token)
    assert revoked.value.status_code == 401


@pytest.mark.parametrize('deactivate_user', [False, True])
async def test_user_updates_can_retain_existing_inactive_assignments(
    context: tuple[AsyncSession, Any, Any, Principal],
    deactivate_user: bool,
) -> None:
    session, _, admin, root = context
    department = await admin.create(session, root, 'departments', {'name': 'Legacy department'})
    role = await admin.create(session, root, 'roles', {'code': 'legacy', 'name': 'Legacy role'})
    assignments = {'department_id': department['id'], 'role_ids': [role['id']]}
    user = await admin.create(
        session,
        root,
        'users',
        {
            'username': 'member',
            'password': 'a-long-test-password',
            **assignments,
        },
    )
    for kind, item in [('departments', department), ('roles', role)]:
        await admin.update(session, root, kind, item['id'], {'is_active': False}, expected_version=1)
    fields = {'is_active': False} if deactivate_user else {'display_name': 'updated profile'}
    updated = await admin.update(
        session,
        root,
        'users',
        user['id'],
        {
            **assignments,
            **fields,
        },
        expected_version=1,
    )
    assert updated['version'] == 2
    assert all(updated[key] == value for key, value in assignments.items())
    assert all(updated[key] == value for key, value in fields.items())


@pytest.mark.parametrize('kind,field', [('departments', 'department_id'), ('roles', 'role_ids')])
@pytest.mark.parametrize('create_user', [False, True])
async def test_new_assignments_to_inactive_resources_are_rejected(
    context: tuple[AsyncSession, Any, Any, Principal],
    kind: str,
    field: str,
    create_user: bool,
) -> None:
    session, _, admin, root = context
    resource_fields = {'name': 'Inactive', 'is_active': False}
    if kind != 'departments':
        resource_fields['code'] = 'inactive'
    item = await admin.create(session, root, kind, resource_fields)
    assignment = {field: item['id'] if kind == 'departments' else [item['id']]}
    if create_user:
        with pytest.raises(AppError) as invalid:
            await admin.create(
                session,
                root,
                'users',
                {
                    'username': 'new-member',
                    'password': 'a-long-test-password',
                    **assignment,
                },
            )
    else:
        user = await admin.create(session, root, 'users', {'username': 'member', 'password': 'a-long-test-password'})
        with pytest.raises(AppError) as invalid:
            await admin.update(session, root, 'users', user['id'], assignment, expected_version=1)
    assert invalid.value.code in {'inactive_department', 'inactive_assignment'}


async def test_retaining_inactive_role_cannot_bypass_operator_permission_scope(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, _, admin, root = context
    role = await admin.create(
        session,
        root,
        'roles',
        {
            'code': 'audit',
            'name': 'Audit',
            'permissions': sorted(grants('system:logs')),
        },
    )
    user = await admin.create(
        session,
        root,
        'users',
        {
            'username': 'auditor',
            'password': 'a-long-test-password',
            'role_ids': [role['id']],
        },
    )
    await admin.update(session, root, 'roles', role['id'], {'is_active': False}, expected_version=1)
    operator = Principal(root.id, 'operator', False, frozenset({'system:users:enabled', 'system:users:update'}))
    with pytest.raises(AppError) as forbidden:
        await admin.update(
            session,
            operator,
            'users',
            user['id'],
            {
                'display_name': 'updated profile',
                'role_ids': [role['id']],
            },
            expected_version=1,
        )
    assert forbidden.value.status_code == 403


async def test_user_options_require_enabled_user_management_even_without_http(
    context: tuple[AsyncSession, Any, Any, Principal],
) -> None:
    session, _, admin, root = context
    disabled = Principal(root.id, 'disabled-reader', False, frozenset({'system:users:read'}))
    with pytest.raises(AppError) as error:
        await admin.user_options(session, disabled)
    assert error.value.status_code == 403
    enabled = Principal(root.id, 'enabled-reader', False, grants('system:users'))
    assert set(await admin.user_options(session, enabled)) == {'departments', 'roles'}
