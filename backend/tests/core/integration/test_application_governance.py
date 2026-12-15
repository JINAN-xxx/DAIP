"""Super-admin switches and quotas never grant access to personal applications or keys."""

import httpx
import pytest
from fastapi import FastAPI

from daip.modules.developer.public import record_public_request
from tests.core.permission_support import account, grants

OWNER_PERMISSIONS = grants('platform:developer', 'create', 'toggle', 'key_create', 'invoke')

FIELDS = {
    'id',
    'name',
    'owner_id',
    'owner_name',
    'owner_enabled',
    'platform_enabled',
    'version',
    'source_file_limit',
    'source_byte_limit',
    'source_count',
    'source_bytes',
}


async def application(client: httpx.AsyncClient) -> dict:
    response = await client.post('/api/developer/applications', json={'name': 'Personal application'})
    assert response.status_code == 201, response.text
    return response.json()


async def test_governance_lists_minimal_metadata_and_keeps_personal_routes_private(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    async with account(admin, app, *OWNER_PERMISSIONS) as (owner, _, user):
        owned = await application(owner)
        await application(admin)
        result = await admin.get('/api/admin/applications', params={'owner_id': user['id'], 'page_size': 1})
        assert result.status_code == 200, result.text
        assert result.json()['total'] == 1
        row = result.json()['items'][0]
        assert set(row) == FIELDS and row['id'] == owned['id']
        assert row['platform_enabled'] and row['owner_enabled']
        assert row['owner_name'] == user['username']
        named = await admin.patch(
            f'/api/admin/users/{user["id"]}',
            json={'display_name': '应用负责人', 'expected_version': user['version']},
        )
        assert named.status_code == 200, named.text
        refreshed = await admin.get('/api/admin/applications', params={'owner_id': user['id']})
        assert refreshed.json()['items'][0]['owner_name'] == '应用负责人'
        by_name = await admin.get('/api/admin/applications', params={'owner_search': '负责人'})
        assert by_name.status_code == 200 and [item['id'] for item in by_name.json()['items']] == [owned['id']]
        by_login = await admin.get('/api/admin/applications', params={'owner_search': user['username']})
        assert by_login.json()['total'] == 1
        path = '/api/developer/applications/' + owned['id']
        for suffix in ['', '/keys', '/resource-access', '/resources']:
            assert (await admin.get(path + suffix)).status_code == 404
        assert (
            await admin.post(
                path + '/keys',
                json={'name': 'Forbidden', 'scopes': ['models:invoke'], 'model_ids': [model_id]},
            )
        ).status_code == 404
        assert (await admin.get('/api/developer/applications')).json()['total'] == 1


@pytest.mark.parametrize(
    'permissions',
    [
        frozenset(),
        grants('system:users'),
        grants('system:users', 'create', 'update', 'delete'),
        grants('ai:credits', 'adjust', 'configure', 'reconcile'),
    ],
)
async def test_governance_is_super_admin_only_even_for_the_application_owner(
    admin: httpx.AsyncClient, app: FastAPI, permissions: frozenset[str]
) -> None:
    async with account(admin, app, *(OWNER_PERMISSIONS | permissions)) as (owner, _, _):
        owned = await application(owner)
        base = '/api/admin/applications/' + owned['id']
        assert (await owner.get('/api/admin/applications')).status_code == 403
        assert (await owner.get(base)).status_code == 403
        assert (await owner.patch(base + '/state', json={'enabled': False, 'expected_version': 1})).status_code == 403
        assert (
            await owner.patch(
                base + '/resource-quota',
                json={'source_file_limit': 10, 'source_byte_limit': 4096, 'expected_version': 1},
            )
        ).status_code == 403
        current = (await owner.get('/api/developer/applications/' + owned['id'])).json()
        assert current['version'] == 1 and current['platform_enabled']


async def test_governance_detail_reports_aggregate_usage_and_credential_health(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    from uuid import uuid4

    from daip.worker.execution import execute_run
    from tests.core.integration.test_developer import admitted

    async with account(admin, app, *OWNER_PERMISSIONS) as (owner, _, _):
        owned = await application(owner)
        other = await application(owner)
        issued = await owner.post(
            '/api/developer/applications/' + owned['id'] + '/keys',
            json={
                'name': 'Private client label',
                'model_ids': [model_id],
                'scopes': ['models:invoke'],
                'resource_rpm_limit': 12,
            },
        )
        assert issued.status_code == 201, issued.text
        credential = issued.json()
        container = app.state.container
        run, identity = await admitted(container, credential['api_key'], model_id)
        await execute_run(container, run.id)
        async with container.database.sessions.begin() as session:
            await record_public_request(session, identity, uuid4(), 'POST', '/v1/private', 429, 'rate_limit_exceeded')
        path = '/api/admin/applications/' + owned['id']
        response = await admin.get(path)
        assert response.status_code == 200, response.text
        detail = response.json()
        assert set(detail['application']) == FIELDS and detail['application']['id'] == owned['id']
        assert detail['last_called_at'] and detail['owner_account_active'] and detail['owner_can_invoke']
        assert detail['usable_keys'] == 1 and detail['expired_keys'] == detail['revoked_keys'] == 0
        assert detail['limits']['resource_rpm'] == {'minimum': '12', 'maximum': '12', 'configured_keys': 1}
        assert detail['requests']['recorded_requests'] == detail['requests']['limit_rejections'] == 1
        assert detail['usage']['executions'] == detail['usage']['completed'] == 1
        assert detail['usage']['failed'] == 0 and detail['usage']['input_tokens'] > 0
        models = detail['authorizations']['models']
        assert models['configured'] == 1 and models['unavailable'] == 0
        (item,) = models['items']
        assert item['id'] == model_id and item['name'] and item['model'] and item['status'] == 'available'
        assert all(
            value not in response.text
            for value in (
                credential['api_key'],
                credential['prefix'],
                credential['name'],
                credential['id'],
                '/v1/private',
            )
        )
        unrelated = (await admin.get('/api/admin/applications/' + other['id'])).json()
        assert (
            unrelated['usable_keys']
            == unrelated['requests']['recorded_requests']
            == unrelated['usage']['executions']
            == 0
        )
        assert unrelated['last_called_at'] is None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as bearer:
            assert (
                await bearer.get(path, headers={'Authorization': 'Bearer ' + credential['api_key']})
            ).status_code == 401
        assert (await admin.get('/api/admin/applications/' + str(uuid4()))).status_code == 404


async def test_governance_names_bound_and_granted_assistants_without_returning_prompts(
    admin: httpx.AsyncClient, model_id: str
) -> None:
    from tests.core.integration.test_assistant_langchain import assistant

    owned = await application(admin)
    other = await application(admin)
    active = await assistant(
        admin, model_id, application_id=owned['id'], name='已授权助手', system_prompt='PRIVATE PROMPT ALPHA'
    )
    queued = await assistant(
        admin, model_id, application_id=owned['id'], name='仅绑定助手', system_prompt='PRIVATE PROMPT BETA'
    )
    unrelated = await assistant(admin, model_id, application_id=other['id'], name='其他应用的助手')
    developer_path = '/api/developer/applications/' + owned['id']
    issued = await admin.post(
        developer_path + '/keys',
        json={'name': 'agent client', 'agent_ids': [active['id']], 'scopes': ['agents:invoke']},
    )
    assert issued.status_code == 201, issued.text
    path = '/api/admin/applications/' + owned['id']
    response = await admin.get(path)
    assert response.status_code == 200, response.text
    assistants = response.json()['authorizations']['assistants']
    assert assistants['configured'] == 1 and assistants['unavailable'] == 0
    rows = {item['id']: item for item in assistants['items']}
    assert set(rows) == {active['id'], queued['id']}
    assert rows[active['id']]['name'] == '已授权助手' and rows[active['id']]['model']
    assert rows[active['id']]['status'] == 'available'
    assert rows[queued['id']]['status'] == 'not_granted'
    assert 'PRIVATE PROMPT' not in response.text and unrelated['name'] not in response.text
    stopped = await admin.post(f'/api/agents/{active["id"]}/disable', json={'expected_version': active['version']})
    assert stopped.status_code == 200, stopped.text
    updated = (await admin.get(path)).json()['authorizations']['assistants']
    assert updated['unavailable'] == 1
    assert any(item['id'] == active['id'] and item['status'] == 'unavailable' for item in updated['items'])


async def test_platform_suspend_fences_keys_and_cannot_be_reenabled_by_owner(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str, provider: object
) -> None:
    async with account(admin, app, *OWNER_PERMISSIONS, 'platform:developer:key_rotate') as (owner, _, _):
        owned = await application(owner)
        path = '/api/developer/applications/' + owned['id']
        issued = await owner.post(
            path + '/keys', json={'name': 'Client', 'model_ids': [model_id], 'scopes': ['models:invoke']}
        )
        assert issued.status_code == 201, issued.text
        assert issued.json()['can_rotate'] is True
        key_path = path + '/keys/' + issued.json()['id']
        assert (await owner.get(key_path)).json()['can_rotate'] is True
        secret = issued.json()['api_key']
        suspended = await admin.patch(
            '/api/admin/applications/' + owned['id'] + '/state', json={'enabled': False, 'expected_version': 1}
        )
        assert suspended.status_code == 200 and not suspended.json()['platform_enabled'], suspended.text
        assert secret not in suspended.text
        assert (await owner.post(path + '/enable', json={})).status_code == 409
        current = (await owner.get(path)).json()
        assert current['status'] == 'disabled' and not current['platform_enabled']
        assert (await owner.get(key_path)).json()['can_rotate'] is False
        assert (await owner.get(path + '/keys')).json()['items'][0]['can_rotate'] is False
        assert (
            await owner.post(
                path + '/keys', json={'name': 'Cannot bypass', 'model_ids': [model_id], 'scopes': ['models:invoke']}
            )
        ).status_code == 409
        rejected = await owner.post(
            '/v1/chat/completions',
            headers={'Authorization': 'Bearer ' + secret},
            json={'model': model_id, 'messages': [{'role': 'user', 'content': 'Must not execute'}]},
        )
        assert rejected.status_code == 401, rejected.text
        assert not provider.requests
        assert (await admin.get(path + '/keys/' + issued.json()['id'])).status_code == 404
        assert (await admin.post(path + '/keys/' + issued.json()['id'] + '/rotate', json={})).status_code == 404


async def test_platform_restore_preserves_the_owners_disabled_state_and_version(
    admin: httpx.AsyncClient, app: FastAPI
) -> None:
    async with account(admin, app, *OWNER_PERMISSIONS) as (owner, _, _):
        owned = await application(owner)
        path = '/api/developer/applications/' + owned['id']
        disabled = await owner.post(path + '/disable', json={})
        assert disabled.status_code == 200
        govern = '/api/admin/applications/' + owned['id'] + '/state'
        stopped = await admin.patch(govern, json={'enabled': False, 'expected_version': disabled.json()['version']})
        assert stopped.status_code == 200
        stale = await admin.patch(govern, json={'enabled': True, 'expected_version': disabled.json()['version']})
        assert stale.status_code == 409
        restored = await admin.patch(govern, json={'enabled': True, 'expected_version': stopped.json()['version']})
        assert restored.status_code == 200 and not restored.json()['owner_enabled']
        assert (await owner.get(path)).json()['status'] == 'disabled'
        assert (await owner.post(path + '/enable', json={})).status_code == 200


async def test_governance_quota_is_versioned_audited_and_does_not_open_personal_access(
    admin: httpx.AsyncClient, app: FastAPI
) -> None:
    async with account(admin, app, *OWNER_PERMISSIONS) as (owner, _, _):
        owned = await application(owner)
        base = '/api/admin/applications/' + owned['id']
        body = {'source_file_limit': 7, 'source_byte_limit': 4096, 'expected_version': 1}
        changed = await admin.patch(base + '/resource-quota', json=body)
        assert changed.status_code == 200 and changed.json()['version'] == 2
        assert (await admin.patch(base + '/resource-quota', json=body)).status_code == 409
        current = (await owner.get('/api/developer/applications/' + owned['id'])).json()
        assert current['source_file_limit'] == 7 and current['source_byte_limit'] == 4096
        assert (await admin.get('/api/developer/applications/' + owned['id'])).status_code == 404
        logs = (await admin.get('/api/admin/logs', params={'kind': 'operation'})).json()
        assert 'applications.resource_quota' in str(logs)


@pytest.mark.parametrize(
    'payload',
    [
        {'source_file_limit': 2147483648, 'source_byte_limit': 4096, 'expected_version': 1},
        {'source_file_limit': 10, 'source_byte_limit': 9007199254740992, 'expected_version': 1},
        {'source_file_limit': 10, 'source_byte_limit': 4096, 'expected_version': 1, 'owner_id': 'injected'},
    ],
)
async def test_governance_rejects_unsafe_or_extra_quota_fields(admin: httpx.AsyncClient, payload: dict) -> None:
    owned = await application(admin)
    response = await admin.patch('/api/admin/applications/' + owned['id'] + '/resource-quota', json=payload)
    assert response.status_code == 422, response.text


async def test_cross_site_governance_writes_are_rejected(admin: httpx.AsyncClient) -> None:
    owned = await application(admin)
    response = await admin.patch(
        '/api/admin/applications/' + owned['id'] + '/state',
        headers={'Origin': 'https://other.invalid'},
        json={'enabled': False, 'expected_version': 1},
    )
    assert response.status_code == 403
    current = (await admin.get('/api/developer/applications/' + owned['id'])).json()
    assert current['platform_enabled'] and current['version'] == 1


@pytest.mark.parametrize('metered', [False, True])
async def test_platform_suspend_stops_admitted_execution_without_consuming_quota(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str, provider: object, metered: bool
) -> None:
    from sqlalchemy import select

    from daip.modules.billing.orm import Invocation, UsageAccount
    from daip.runtime.orm import Run
    from daip.worker.execution import execute_run
    from tests.core.billing_support import enable_free_billing
    from tests.core.integration.test_developer import admitted

    if metered:
        await enable_free_billing(admin)
    async with account(admin, app, *OWNER_PERMISSIONS) as (owner, _, _):
        owned = await application(owner)
        issued = await owner.post(
            '/api/developer/applications/' + owned['id'] + '/keys',
            json={'name': 'Admitted client', 'model_ids': [model_id], 'scopes': ['models:invoke']},
        )
        assert issued.status_code == 201, issued.text
        container = app.state.container
        run, identity = await admitted(container, issued.json()['api_key'], model_id)
        stopped = await admin.patch(
            '/api/admin/applications/' + owned['id'] + '/state',
            json={'enabled': False, 'expected_version': 1},
        )
        assert stopped.status_code == 200, stopped.text
        await execute_run(container, run.id)
        async with container.database.sessions() as session:
            persisted = await session.get(Run, run.id)
            invocation = await session.scalar(select(Invocation).where(Invocation.run_id == run.id))
            wallet = await session.get(UsageAccount, identity.owner_id)
            assert persisted.status == 'failed' and not persisted.provider_started
            assert invocation.status == 'known' and invocation.charged_tokens == 0
            assert wallet.reserved_tokens == wallet.used_tokens == 0
        assert provider.requests == []
