import json
from uuid import uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.core.integration.test_builtin_role_migration import _version
from tests.core.permission_support import account, grants
from zhiheng.bootstrap.migrations import migrate
from zhiheng.bootstrap.settings import Settings
from zhiheng.shared.permission_policy import DEPARTMENT_USAGE_SCOPE_CODES, MEMBER_SCOPE_CODES


async def test_role_writes_require_one_member_scope(admin: httpx.AsyncClient, app: FastAPI) -> None:
    permissions = ['system:users:enabled', 'system:users:read']
    for scopes in ([], list(MEMBER_SCOPE_CODES[:2])):
        response = await admin.post('/api/admin/roles', json={'name': '范围', 'permissions': permissions + scopes})
        assert response.status_code == 400 and response.json()['error']['code'] == 'invalid_member_scope'
    created = await admin.post(
        '/api/admin/roles', json={'name': '本部门', 'permissions': [*permissions, MEMBER_SCOPE_CODES[0]]}
    )
    assert created.status_code == 201, created.text
    role = created.json()
    rejected = await admin.patch(
        f'/api/admin/roles/{role["id"]}',
        json={'expected_version': role['version'], 'permissions': permissions},
    )
    assert rejected.status_code == 400 and rejected.json()['error']['code'] == 'invalid_member_scope'
    assert (await admin.get(f'/api/admin/roles/{role["id"]}')).json()['permissions'] == role['permissions']


async def test_member_and_storage_directories_share_scopes(admin: httpx.AsyncClient, app: FastAPI) -> None:
    async def department(name: str, parent_id: str | None = None) -> str:
        response = await admin.post('/api/admin/departments', json={'name': name, 'parent_id': parent_id})
        assert response.status_code == 201, response.text
        return response.json()['id']

    own = await department('甲组')
    child = await department('甲组下级', own)
    other = await department('乙组')
    options = (await admin.get('/api/admin/users/options')).raise_for_status().json()
    assert {item['id']: item['parent_id'] for item in options['departments']} == {
        own: None,
        child: own,
        other: None,
    }
    department_users = set()
    for index, dept in enumerate([child, other]):
        response = await admin.post(
            '/api/admin/users',
            json={'username': f'scope-user-{index}', 'password': 'isolated-scope-test', 'department_id': dept},
        )
        assert response.status_code == 201, response.text
        department_users.add(response.json()['id'])

    for index, code in enumerate(MEMBER_SCOPE_CODES):
        permissions = grants('system:users', code.rsplit(':', 1)[1]) | grants('ai:storage')
        async with account(admin, app, *permissions) as (client, _, identity):
            placed = await admin.patch(
                f'/api/admin/users/{identity["id"]}',
                json={'expected_version': identity['version'], 'department_id': own},
            )
            assert placed.status_code == 200, placed.text
            users = await client.get('/api/admin/users')
            files = await client.get('/api/files/users')
            assert users.status_code == files.status_code == 200
            user_ids = {row['id'] for row in users.json()['items']}
            file_user_ids = {row['id'] for row in files.json()}
            assert user_ids == file_user_ids
            assert identity['id'] in user_ids
            assert len(user_ids.intersection(department_users)) == index
            options = (await client.get('/api/admin/users/options')).raise_for_status().json()
            expected_departments: dict[str, str | None] = {own: None}
            if index > 0:
                expected_departments[child] = own
            if index > 1:
                expected_departments[other] = None
            assert {item['id']: item['parent_id'] for item in options['departments']} == expected_departments


async def test_member_scope_migration_normalizes_existing_roles(settings: Settings) -> None:
    await _version(settings, '0057_skill_market_review')
    engine = create_async_engine(settings.database_url.get_secret_value())
    try:
        root = ['system:users:enabled', 'system:users:read']
        original = {
            'scope-platform': [*root, 'system:notice_settings:read'],
            'scope-local': [*root, MEMBER_SCOPE_CODES[0]],
            'scope-tree': [*root, *MEMBER_SCOPE_CODES[:2]],
        }
        async with engine.begin() as db:
            for code, permissions in original.items():
                await db.execute(
                    text(
                        'INSERT INTO identity_roles (id, code, name, permissions, is_active, remark, version, '
                        'created_at, updated_at) VALUES (:id,:code,:code,CAST(:permissions AS json),true,'
                        "'',1,now(),now())"
                    ),
                    {'id': uuid4(), 'code': code, 'permissions': json.dumps(permissions)},
                )
        await migrate(settings)
        async with engine.connect() as db:
            result = await db.execute(
                text("SELECT code,permissions,version FROM identity_roles WHERE code LIKE 'scope-%'")
            )
            roles = {code: (set(codes), version) for code, codes, version in result}
        assert roles == {
            'scope-platform': ({*root, MEMBER_SCOPE_CODES[2]}, 2),
            'scope-local': ({*root, MEMBER_SCOPE_CODES[0]}, 1),
            'scope-tree': ({*root, MEMBER_SCOPE_CODES[1]}, 2),
        }
    finally:
        await engine.dispose()


async def test_usage_scope_rejects_conflicting_role_permissions(admin: httpx.AsyncClient) -> None:
    base = grants('platform:usage')
    own, tree = DEPARTMENT_USAGE_SCOPE_CODES
    created = await admin.post('/api/admin/roles', json={'name': '查看用量', 'permissions': sorted(base | {own})})
    assert created.status_code == 201, created.text
    role = created.json()
    rejected = await admin.patch(
        f'/api/admin/roles/{role["id"]}',
        json={'expected_version': role['version'], 'permissions': sorted(base | {own, tree})},
    )
    assert rejected.status_code == 400 and rejected.json()['error']['code'] == 'invalid_department_usage_scope'
    assert (await admin.get(f'/api/admin/roles/{role["id"]}')).json()['permissions'] == role['permissions']
    closed = await admin.patch(
        f'/api/admin/roles/{role["id"]}', json={'expected_version': role['version'], 'permissions': sorted(base)}
    )
    assert closed.status_code == 200 and set(closed.json()['permissions']) == base


async def test_usage_scope_migration_preserves_effective_scope(settings: Settings) -> None:
    await _version(settings, '0058_member_scope')
    engine = create_async_engine(settings.database_url.get_secret_value())
    try:
        root = grants('platform:usage')
        own, tree = DEPARTMENT_USAGE_SCOPE_CODES
        before = {
            'usage-both': root | {own, tree},
            'usage-own': root | {own},
            'usage-tree': root | {tree},
            'usage-closed': root,
            'usage-off': (root - {'platform:usage:enabled'}) | {own, tree},
        }
        async with engine.begin() as db:
            for code, permissions in before.items():
                await db.execute(
                    text(
                        'INSERT INTO identity_roles (id, code, name, permissions, is_active, remark, version, '
                        'created_at, updated_at) VALUES (:id,:code,:code,CAST(:permissions AS json),true,'
                        "'',1,now(),now())"
                    ),
                    {'id': uuid4(), 'code': code, 'permissions': json.dumps(sorted(permissions))},
                )
        await migrate(settings)
        async with engine.connect() as db:
            result = await db.execute(
                text("SELECT code,permissions,version FROM identity_roles WHERE code LIKE 'usage-%'")
            )
            after = {code: (set(codes), version) for code, codes, version in result}
        assert after == {
            'usage-both': (before['usage-both'] - {own}, 2),
            'usage-own': (before['usage-own'], 1),
            'usage-tree': (before['usage-tree'], 1),
            'usage-closed': (before['usage-closed'], 1),
            'usage-off': (before['usage-off'] - {own}, 2),
        }
    finally:
        await engine.dispose()
