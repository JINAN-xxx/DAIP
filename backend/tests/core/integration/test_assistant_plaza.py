from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from daip.modules.agents.orm import AgentRunAudit
from daip.runtime.orm import Run
from tests.core.integration.test_assistant_langchain import assistant, execute, send
from tests.core.permission_support import account, grants
from tests.core.provider import ProviderServer


async def approve_plaza(
    admin: httpx.AsyncClient,
    applicant: httpx.AsyncClient,
    base: str,
    version: int,
    *,
    department: str | None = None,
    allow_knowledge: bool = False,
    allow_source_display: bool = False,
) -> httpx.Response:
    submitted = await applicant.put(
        f'{base}/plaza',
        json={
            'expected_version': version,
            'department_id': department,
            'allow_knowledge': allow_knowledge,
            'allow_source_display': allow_source_display,
            'reason': '广场发布回归',
        },
    )
    assert submitted.status_code == 200 and submitted.json()['status'] == 'pending', submitted.text
    application_id = submitted.json()['id']
    decided = await admin.post(
        f'/api/agents/plaza/applications/{application_id}/review',
        json={'approve': True, 'department_id': department},
    )
    assert decided.status_code == 200 and decided.json()['status'] == 'approved', decided.text
    return await applicant.get(base)


async def test_plaza_preserves_published_version_and_caller_boundaries(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str, provider: ProviderServer
) -> None:
    agent = await assistant(admin, model_id, name='Published name', system_prompt='PUBLISHED PROMPT')
    base = f'/api/agents/{agent["id"]}'
    detail = f'/api/agents/plaza/{agent["id"]}'
    assert not (await admin.get('/api/agents/plaza')).json()['items']
    assert (await admin.get(detail)).status_code == 404
    published = await approve_plaza(admin, admin, base, agent['version'])
    assert published.status_code == 200, published.text
    changed = await admin.patch(
        base,
        json={
            'name': 'Unpublished draft',
            'model_id': model_id,
            'system_prompt': 'PRIVATE DRAFT',
            'max_tokens': 32,
            'expected_version': published.json()['version'],
        },
    )
    assert changed.status_code == 200, changed.text
    assert (
        await admin.put(f'{base}/plaza', json={'expected_version': agent['version'], 'reason': '过期版本'})
    ).status_code == 409

    permissions = grants('platform:agents', 'use', 'publish', 'update')
    async with account(admin, app, *permissions) as (member, _, user):
        directory = await member.get('/api/agents/plaza', params={'search': 'Published'})
        assert directory.status_code == 200, directory.text
        public = directory.json()['items']
        assert public == [
            {
                'id': agent['id'],
                'name': 'Published name',
                'description': '',
                'welcome_message': '',
                'plaza_version': published.json()['plaza_version'],
                'can_start': True,
            }
        ]
        assert (await member.get(detail)).json() == public[0]
        assert (await member.get(base)).status_code == 404
        assert (await member.get('/api/agents')).json()['items'] == []
        assert (
            await member.put(
                f'{base}/plaza', json={'expected_version': changed.json()['version'], 'reason': '权限验证'}
            )
        ).status_code == 403
        body = {'client_request_id': str(uuid4())}
        assert (await member.post(f'{base}/conversations', json=body)).status_code == 404
        response = await member.post(f'{base}/conversations?plaza=true', json=body)
        assert response.status_code == 201, response.text
        cid = response.json()['id']
        assert response.json()['name'] == 'Published name'
        assert (await member.get(f'{base}/conversations')).json() == []
        assert (await admin.get(f'{base}/conversations/{cid}')).status_code == 404

        runs = f'{base}/conversations/{cid}/runs'
        run = await member.post(runs, json={'client_request_id': str(uuid4()), 'message': 'Hi'})
        assert run.status_code == 202, run.text
        await execute(app, run.json()['id'])
        assert provider.requests[-1]['messages'][0]['content'] == 'PUBLISHED PROMPT'
        async with app.state.container.database.sessions() as session:
            stored = await session.scalar(select(Run).where(Run.id == UUID(run.json()['id'])))
            assert stored is not None and str(stored.owner_id) == str(stored.billing_owner_id) == user['id']

        republished = await approve_plaza(admin, admin, base, changed.json()['version'])
        assert republished.status_code == 200, republished.text
        assert (await member.get(detail)).json()['name'] == 'Unpublished draft'
        removed = await admin.request(
            'DELETE', f'{base}/plaza', json={'expected_version': republished.json()['plaza_version']}
        )
        assert removed.status_code == 204 and not removed.content
        assert (await member.get(detail)).status_code == 404
        assert (await member.get('/api/agents/plaza/history')).json()[0]['id'] == cid
        assert (await member.get(f'{base}/conversations/{cid}')).status_code == 200
        assert (
            await member.post(runs, json={'client_request_id': str(uuid4()), 'message': 'Again'})
        ).status_code == 404
        logs = (await admin.get('/api/admin/logs', params={'kind': 'operation', 'search': '广场助手'})).json()['items']
        assert [row['action'] for row in logs if row['resource_id'] == agent['id']] == [
            'agent.plaza.withdraw',
            'agent.plaza.approved',
            'agent.plaza.apply',
            'agent.plaza.approved',
            'agent.plaza.apply',
        ]


async def test_legacy_enable_permission_does_not_grant_plaza_mutation(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    async with account(admin, app, *grants('platform:agents', 'create', 'publish')) as (member, _, _):
        agent = await assistant(member, model_id)
        base = f'/api/agents/{agent["id"]}'
        version = {'expected_version': agent['version']}
        assert (await member.put(f'{base}/plaza', json={**version, 'reason': '未授权申请'})).status_code == 403
        assert (await member.request('DELETE', f'{base}/plaza', json=version)).status_code == 404
        disabled = await member.post(f'{base}/disable', json=version)
        assert disabled.status_code == 200 and disabled.json()['status'] == 'disabled'


async def test_delegated_plaza_permission_owns_publication_and_admin_can_only_take_it_down(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    admin_agent = await assistant(admin, model_id, name='Admin assistant')
    admin_base = f'/api/agents/{admin_agent["id"]}'
    async with account(admin, app, *grants('platform:agents', 'create', 'update', 'publish', 'plaza_publish')) as (
        member,
        _,
        _,
    ):
        agent = await assistant(member, model_id, name='Delegated assistant')
        base = f'/api/agents/{agent["id"]}'
        detail = f'/api/agents/plaza/{agent["id"]}'
        assert (
            await member.put(
                f'{admin_base}/plaza', json={'expected_version': admin_agent['version'], 'reason': '权限验证'}
            )
        ).status_code == 404
        published = await approve_plaza(admin, member, base, agent['version'])
        assert published.status_code == 200, published.text
        old_version = published.json()['plaza_version']
        async with account(admin, app, *grants('platform:agents', 'plaza_publish')) as (other, _, _):
            assert (
                await other.request('DELETE', f'{base}/plaza', json={'expected_version': old_version})
            ).status_code == 404
            assert (
                await other.put(f'{base}/plaza', json={'expected_version': old_version, 'reason': '权限验证'})
            ).status_code == 404
        assert (await admin.get(base)).status_code == 404
        assert (
            await admin.put(
                f'{base}/plaza', json={'expected_version': published.json()['version'], 'reason': '权限验证'}
            )
        ).status_code == 404

        new = await approve_plaza(admin, member, base, published.json()['version'])
        assert new.status_code == 200, new.text
        revision = new.json()['plaza_version']
        assert (await admin.get(detail)).json()['plaza_version'] == revision
        stale = await admin.request('DELETE', f'{base}/plaza', json={'expected_version': old_version})
        assert stale.status_code == 409
        assert stale.json()['error']['code'] == 'assistant_plaza_version_conflict'

        disabled = await member.post(f'{base}/disable', json={'expected_version': new.json()['version']})
        assert disabled.status_code == 200 and disabled.json()['plaza_version'] == revision
        assert (await admin.get(detail)).status_code == 404
        resumed = await member.post(f'{base}/enable', json={'expected_version': disabled.json()['version']})
        assert resumed.status_code == 200 and (await admin.get(detail)).json()['plaza_version'] == revision

        removed = await admin.request('DELETE', f'{base}/plaza', json={'expected_version': revision})
        assert removed.status_code == 204 and not removed.content
        current = (await member.get(base)).json()
        assert current['status'] == 'enabled' and current['plaza_version'] is None
        assert current['system_prompt'] == agent['system_prompt']
        republished = await approve_plaza(admin, member, base, current['version'])
        assert republished.status_code == 200, republished.text
        removed = await member.request(
            'DELETE', f'{base}/plaza', json={'expected_version': republished.json()['plaza_version']}
        )
        assert removed.status_code == 204 and not removed.content


async def test_plaza_review_can_be_granted_without_publication_or_admin_rights(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    catalog = await admin.get('/api/admin/permissions')
    assert catalog.status_code == 200, catalog.text
    assert any(
        item['code'] == 'platform:agents:plaza_review' and item['label'] == '上架审批'
        for item in catalog.json()['items']
    )
    department = await admin.post('/api/admin/departments', json={'name': '试点部门'})
    assert department.status_code == 201, department.text
    department_id = department.json()['id']
    queue = '/api/agents/plaza/applications'
    departments = '/api/agents/plaza/departments'
    applicant_permissions = grants('platform:agents', 'create', 'publish', 'plaza_publish')
    async with (
        account(admin, app, *applicant_permissions) as (owner, _, _),
        account(admin, app, *grants('platform:agents', 'plaza_review')) as (reviewer, role, user),
    ):
        agent = await assistant(owner, model_id)
        publication = f'/api/agents/{agent["id"]}/plaza'
        submission = {'expected_version': agent['version'], 'reason': '申请全员使用'}
        pending = await owner.put(publication, json=submission)
        assert pending.status_code == 200, pending.text
        application_id = pending.json()['id']
        decision = f'{queue}/{application_id}/review'
        assert (await owner.get(queue)).json()[0]['id'] == application_id
        assert (await owner.get(queue, params={'review': 'true'})).status_code == 403
        assert (await owner.post(decision, json={'approve': True, 'department_id': None})).status_code == 403
        assert (await reviewer.get(queue)).json() == []
        reviewed = (await reviewer.get(queue, params={'review': 'true'})).json()[0]
        assert reviewed['id'] == application_id and reviewed['model_name'] == 'Local text'
        assert (await reviewer.get(departments)).json() == [{'id': department_id, 'name': '试点部门'}]
        assert (await reviewer.put(publication, json=submission)).status_code == 403
        assert (await reviewer.get(f'/api/agents/{agent["id"]}')).status_code == 404

        rejected = await reviewer.post(
            decision, json={'approve': False, 'department_id': None, 'note': '请先限定试点范围'}
        )
        assert rejected.status_code == 200 and rejected.json()['status'] == 'rejected', rejected.text
        resubmitted = await owner.put(publication, json=submission)
        assert resubmitted.status_code == 200, resubmitted.text
        decision = f'{queue}/{resubmitted.json()["id"]}/review'
        approved = await reviewer.post(decision, json={'approve': True, 'department_id': department_id})
        assert approved.status_code == 200 and approved.json()['status'] == 'approved', approved.text
        assert approved.json()['config']['department_id'] == department_id
        revision = (await owner.get(f'/api/agents/{agent["id"]}')).json()['plaza_version']
        assert (await reviewer.request('DELETE', publication, json={'expected_version': revision})).status_code == 404
        public_url = f'/api/agents/plaza/{agent["id"]}'
        assert (await reviewer.get(public_url)).status_code == 404
        assigned = await admin.patch(
            f'/api/admin/users/{user["id"]}',
            json={'expected_version': user['version'], 'department_id': department_id},
        )
        assert assigned.status_code == 200, assigned.text
        assert (await reviewer.get(public_url)).status_code == 200

        revoked = await admin.patch(
            f'/api/admin/roles/{role["id"]}',
            json={'expected_version': role['version'], 'permissions': sorted(grants('platform:agents'))},
        )
        assert revoked.status_code == 200, revoked.text
        assert (await reviewer.get(queue, params={'review': 'true'})).status_code == 403
        assert (await reviewer.get(departments)).status_code == 403
        assert (await reviewer.post(decision, json={'approve': True, 'department_id': None})).status_code == 403
        assert (await admin.get(queue, params={'review': 'true'})).status_code == 200


async def test_deleting_assistant_withdraws_pending_application(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    permissions = grants('platform:agents', 'create', 'delete', 'publish', 'plaza_publish')
    async with account(admin, app, *permissions) as (owner, _, _):
        agent = await assistant(owner, model_id)
        base = f'/api/agents/{agent["id"]}'
        submitted = await owner.put(
            f'{base}/plaza', json={'expected_version': agent['version'], 'reason': '申请待审批'}
        )
        assert submitted.status_code == 200, submitted.text
        application_id = submitted.json()['id']
        deleted = await owner.request('DELETE', base, json={})
        assert deleted.status_code == 200, deleted.text
        queue = await admin.get('/api/agents/plaza/applications', params={'review': 'true'})
        assert queue.status_code == 200, queue.text
        current = next(item for item in queue.json() if item['id'] == application_id)
        assert current['status'] == 'withdrawn' and current['review_note'] == '助手已删除'
        decision = await admin.post(
            f'/api/agents/plaza/applications/{application_id}/review',
            json={'approve': True, 'department_id': None},
        )
        assert decision.status_code == 409, decision.text
        assert decision.json()['error']['code'] == 'plaza_application_closed'


async def test_plaza_display_changes_do_not_invalidate_queued_turns(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str, provider: ProviderServer
) -> None:
    agent = await assistant(admin, model_id, name='Original')
    base = f'/api/agents/{agent["id"]}'

    async def publish(version: int) -> dict:
        response = await approve_plaza(admin, admin, base, version)
        assert response.status_code == 200, response.text
        return response.json()

    async def republish(version: int, *, prompt: str) -> dict:
        response = await admin.patch(
            base,
            json={
                'name': 'Updated',
                'description': 'New description',
                'model_id': model_id,
                'system_prompt': prompt,
                'max_tokens': 32,
                'expected_version': version,
            },
        )
        assert response.status_code == 200, response.text
        return await publish(response.json()['version'])

    first_version = await publish(agent['version'])
    conversation = await admin.post(f'{base}/conversations?plaza=true', json={'client_request_id': str(uuid4())})
    assert conversation.status_code == 201, conversation.text
    cid = conversation.json()['id']
    first = await send(admin, agent['id'], cid, 'First')
    display_update = await republish(first_version['version'], prompt='ORIGINAL SYSTEM')
    assert (await admin.get(f'{base}/conversations/{cid}')).json()['conversation']['name'] == 'Original'
    await execute(app, first['id'])
    assert provider.requests[-1]['messages'][0]['content'] == 'ORIGINAL SYSTEM'
    async with app.state.container.database.sessions() as session:
        audit = await session.get(AgentRunAudit, UUID(first['id']))
        assert audit is not None and audit.execution is not None
        assert audit.execution['plaza_version'] == first_version['plaza_version']

    second = await send(admin, agent['id'], cid, 'Second')
    await republish(display_update['version'], prompt='CHANGED SYSTEM')
    requests = len(provider.requests)
    await execute(app, second['id'])
    assert len(provider.requests) == requests
    result = (await admin.get(f'{base}/conversations/{cid}')).json()['turns'][-1]['run']
    assert result['error']['code'] == 'assistant_configuration_changed'
