import asyncio
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from daip.runtime.orm import Run
from daip.worker.execution import execute_run
from tests.core.integration.test_public_protocol import drive, provision
from tests.core.permission_support import (
    member_agent_work_permissions,  # noqa: F401 - registered by pytest through usefixtures
)
from tests.core.provider import ProviderServer


def config(model_id: str, **changes: object) -> dict[str, object]:
    return {'name': '研究助手', 'model_id': model_id, 'max_tokens': 32, **changes}


def public_request(message: str = 'q', **options: object) -> dict[str, object]:
    return {'user': 'test-user', 'message': message, 'client_request_id': str(uuid4()), **options}


async def issue_agent_key(admin: httpx.AsyncClient, agent: dict, **options: object) -> dict:
    response = await admin.post(
        f'/api/developer/applications/{agent["application_id"]}/keys',
        json={'name': 'Assistant integration', 'scopes': ['agents:invoke'], 'agent_ids': [agent['id']], **options},
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_agent_lifecycle_isolates_publication_and_protects_model(admin: httpx.AsyncClient, model_id: str) -> None:
    application, _ = await provision(admin, model_id)
    created = await admin.post('/api/agents', json=config(model_id, application_id=application))
    assert created.status_code == 201, created.text
    agent = created.json()
    assert agent['version'] == 1 and agent['status'] == 'disabled'
    published = await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})
    assert published.status_code == 200, published.text
    assert published.json()['status'] == 'enabled'
    edited = await admin.patch(f'/api/agents/{agent["id"]}', json=config(model_id, name='草稿', expected_version=2))
    assert edited.status_code == 200, edited.text
    assert edited.json()['name'] == '草稿' and edited.json()['status'] == 'enabled'
    assert (await admin.post(f'/api/agents/{agent["id"]}/disable', json={'expected_version': 2})).status_code == 409
    assert (
        await admin.delete(f'/api/agents/{agent["id"]}', headers={'Content-Type': 'application/json'})
    ).status_code == 200
    assert (await admin.get(f'/api/agents/{agent["id"]}')).status_code == 404
    assert (
        await admin.delete(f'/api/models/{model_id}', headers={'Content-Type': 'application/json'})
    ).status_code == 409


@pytest.mark.asyncio
async def test_preview_freezes_context_and_idempotency(
    admin: httpx.AsyncClient, model_id: str, app: object, provider: object
) -> None:
    agent = (
        await admin.post(
            '/api/agents',
            json=config(
                model_id,
                system_prompt='SYSTEM',
                welcome_message='NEVER_SEND',
                skill_slugs=['document-summary'],
                temperature=0.25,
            ),
        )
    ).json()
    request = {
        'client_request_id': str(uuid4()),
        'messages': [{'role': 'assistant', 'content': 'history'}, {'role': 'user', 'content': 'question'}],
    }
    admitted = await admin.post(f'/api/agents/{agent["id"]}/preview', json=request)
    assert admitted.status_code == 202, admitted.text
    assert admitted.json()['resource_type'] == 'agent_preview'
    assert (await admin.post(f'/api/agents/{agent["id"]}/preview', json=request)).json()['id'] == admitted.json()['id']
    assert (
        await admin.post(
            f'/api/agents/{agent["id"]}/preview', json={**request, 'messages': [{'role': 'user', 'content': 'changed'}]}
        )
    ).status_code == 409
    assert (
        await admin.patch(f'/api/agents/{agent["id"]}', json=config(model_id, expected_version=1, system_prompt='NEW'))
    ).status_code == 200
    await execute_run(app.state.container, UUID(admitted.json()['id']))
    wire = provider.requests[-1]
    assert wire['messages'][0]['content'] == 'SYSTEM'
    assert '文档总结' in wire['messages'][1]['content']
    assert wire['messages'][2:] == [
        {'role': 'assistant', 'content': 'history'},
        {'role': 'user', 'content': 'question'},
    ]
    assert wire['temperature'] == 0.25 and wire['max_completion_tokens'] == 32
    assert 'NEVER_SEND' not in str(wire)
    result = await admin.get(f'/api/runs/{admitted.json()["id"]}')
    assert result.json()['text'] == '你好' and result.json()['reasoning'] == ''


@pytest.mark.asyncio
async def test_public_agent_uses_publication_and_hides_binding(
    admin: httpx.AsyncClient, model_id: str, app: object, provider: object
) -> None:
    application, key = await provision(admin, model_id)
    agent = (
        await admin.post('/api/agents', json=config(model_id, application_id=application, system_prompt='PUBLISHED'))
    ).json()
    endpoint = f'/v1/agents/{agent["id"]}/chat/completions'
    body = public_request('hello')
    assert (
        await admin.post(endpoint, headers={'Authorization': 'Bearer ' + key['api_key']}, json=body)
    ).status_code == 403
    assert (await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})).status_code == 200
    key = await issue_agent_key(admin, agent)
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    connection = (await admin.get('/api/models')).json()[0]['connection_id']
    replacement = await admin.post(
        '/api/models',
        json={
            'name': 'Replacement',
            'connection_id': connection,
            'upstream_model': 'local-text-v2',
            'max_output_tokens': 64,
        },
    )
    assert replacement.status_code == 201, replacement.text
    replacement_id = replacement.json()['id']
    assert (
        await admin.patch(
            f'/api/agents/{agent["id"]}',
            json=config(replacement_id, application_id=application, expected_version=2, system_prompt='LATEST'),
        )
    ).status_code == 200
    response = await drive(app.state.container, asyncio.create_task(admin.post(endpoint, headers=headers, json=body)))
    assert response.status_code == 200, response.text
    assert response.json()['model'] == replacement_id
    assert response.json()['choices'][0]['message']['content'] == '你好'
    assert provider.requests[-1]['messages'][0]['content'] == 'LATEST'
    async with app.state.container.database.sessions() as session:
        run = await session.scalar(select(Run).where(Run.resource_type == 'agent_invocation'))
        assert str(run.resource_id) == agent['id']
    assert (await admin.get('/v1/models', headers=headers)).status_code == 403
    sibling = (await admin.post('/api/agents', json=config(model_id, application_id=application))).json()
    assert (await admin.post(f'/api/agents/{sibling["id"]}/enable', json={'expected_version': 1})).status_code == 200
    assert (
        await admin.post(f'/v1/agents/{sibling["id"]}/chat/completions', headers=headers, json=body)
    ).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'changes',
    [
        {'name': '\x00'},
        {'system_prompt': '\ud800'},
        {'temperature': True},
        {'temperature': float('inf')},
        {'max_tokens': True},
        {'max_tokens': 65},
        {'history_rounds': True},
        {'history_rounds': 1.0},
        {'history_rounds': -1},
        {'history_rounds': 21},
        {'knowledge_top_k': True},
        {'knowledge_top_k': 1.0},
        {'knowledge_top_k': 0},
        {'knowledge_top_k': 16},
        {'skill_slugs': ['document-summary'] * 2},
    ],
)
async def test_agent_strict_validation(admin: httpx.AsyncClient, model_id: str, changes: dict[str, object]) -> None:
    import json

    result = await admin.post(
        '/api/agents', content=json.dumps(config(model_id, **changes)), headers={'Content-Type': 'application/json'}
    )
    assert result.status_code == 422, result.text


@pytest.mark.asyncio
async def test_knowledge_fails_explicitly_and_owner_is_hidden(admin: httpx.AsyncClient, model_id: str) -> None:
    response = await admin.post('/api/agents', json=config(model_id, knowledge_base_ids=[str(uuid4())]))
    assert response.status_code == 404 and response.json()['error']['code'] == 'knowledge_not_found'
    agent = (await admin.post('/api/agents', json=config(model_id))).json()
    await admin.post('/api/auth/logout')
    await admin.post('/api/auth/login', json={'username': 'member', 'password': 'platform-test-password'})
    assert (await admin.get(f'/api/agents/{agent["id"]}')).status_code == 404


@pytest.mark.asyncio
async def test_model_output_can_exceed_131072_and_still_requires_an_integer(
    admin: httpx.AsyncClient, model_id: str
) -> None:
    assert (await admin.patch(f'/api/models/{model_id}', json={'max_output_tokens': 131072})).status_code == 200
    assert (await admin.patch(f'/api/models/{model_id}', json={'max_output_tokens': 131073})).status_code == 200
    assert (await admin.patch(f'/api/models/{model_id}', json={'max_output_tokens': True})).status_code == 422


@pytest.mark.asyncio
async def test_reasoning_projects_before_content_and_survives_cancel(
    admin: httpx.AsyncClient, model_id: str, app: object, provider: object
) -> None:
    await admin.patch(f'/api/models/{model_id}', json={'upstream_model': 'reasoning-silent'})
    conversation = (await admin.post('/api/chat/conversations', json={})).json()
    response = await admin.post(
        f'/api/chat/conversations/{conversation["id"]}/runs',
        json={'model_id': model_id, 'message': 'q', 'client_request_id': str(uuid4())},
    )
    assert response.status_code == 202, response.text
    run_id = response.json()['id']
    task = asyncio.create_task(execute_run(app.state.container, UUID(run_id)))
    for _ in range(100):
        snapshot = (await admin.get(f'/api/runs/{run_id}')).json()
        if snapshot.get('reasoning'):
            break
        await asyncio.sleep(0.02)
    assert snapshot.get('reasoning') == '先思考', snapshot
    assert snapshot['text'] == ''
    assert (await admin.post(f'/api/runs/{run_id}/cancel', json={})).status_code == 200
    await asyncio.wait_for(task, 2)
    final = (await admin.get(f'/api/runs/{run_id}')).json()
    assert final['status'] == 'cancelled' and final['reasoning'] == '先思考'
    assert len(provider.requests) == 1


@pytest.mark.asyncio
async def test_admin_cannot_manage_foreign_agent_and_owner_preview_keeps_own_billing(
    admin: httpx.AsyncClient, model_id: str, app: object, provider: object
) -> None:
    from daip.modules.agents.orm import AgentRunAudit
    from daip.modules.billing.orm import Invocation

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as member:
        await member.post('/api/auth/login', json={'username': 'member', 'password': 'platform-test-password'})
        member_app = (
            await member.post('/api/developer/applications', json={'name': 'Owned', 'code': uuid4().hex})
        ).json()
        agent = (await member.post('/api/agents', json=config(model_id, application_id=member_app['id']))).json()
        admin_app, _ = await provision(admin, model_id)
        assert (
            await admin.patch(
                f'/api/agents/{agent["id"]}', json=config(model_id, application_id=admin_app, expected_version=1)
            )
        ).status_code == 404
        assert (await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})).status_code == 404
        assert (await member.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})).status_code == 200
        request = {'client_request_id': str(uuid4()), 'messages': [{'role': 'user', 'content': 'admin preview'}]}
        assert (await admin.post(f'/api/agents/{agent["id"]}/preview', json=request)).status_code == 404
        preview = await member.post(f'/api/agents/{agent["id"]}/preview', json=request)
        assert preview.status_code == 202, preview.text
        await execute_run(app.state.container, UUID(preview.json()['id']))
        result = (await member.get(f'/api/runs/{preview.json()["id"]}')).json()
        assert result['status'] == 'completed', result
        assert (await admin.get(f'/api/runs/{preview.json()["id"]}')).status_code == 404
        async with app.state.container.database.sessions() as session:
            invocation = await session.scalar(select(Invocation).where(Invocation.run_id == UUID(preview.json()['id'])))
            run = await session.get(Run, UUID(preview.json()['id']))
            audit = await session.get(AgentRunAudit, UUID(preview.json()['id']))
            assert str(invocation.user_id) == agent['owner_id'] == str(audit.owner_id) == str(run.billing_owner_id)
            assert run.owner_id == invocation.user_id


async def test_latest_configuration_releases_unused_resources_without_publication_history(
    admin: httpx.AsyncClient, model_id: str, app: object
) -> None:
    from sqlalchemy import text

    from tests.core.integration.test_skills import install

    skill = await install(admin, 'bound-agent')
    agent = (await admin.post('/api/agents', json=config(model_id, skill_slugs=[skill['slug']]))).json()
    enabled = await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})
    assert enabled.status_code == 200, enabled.text
    changed = await admin.patch(f'/api/agents/{agent["id"]}', json=config(model_id, expected_version=2))
    assert changed.status_code == 200 and changed.json()['status'] == 'enabled'
    await admin.patch(f'/api/skills/{skill["id"]}/status', json={'status': 'disabled', 'expected_version': 1})
    response = await admin.delete(f'/api/skills/{skill["id"]}', headers={'content-type': 'application/json'})
    assert response.status_code == 200, response.text
    async with app.state.container.database.sessions() as session:
        assert await session.scalar(text("SELECT to_regclass('public.agent_versions') IS NULL"))


@pytest.mark.asyncio
async def test_model_delete_and_agent_create_are_serialized(
    admin: httpx.AsyncClient, model_id: str, app: object
) -> None:
    container = app.state.container
    # Force delete to hold the model lock while the independent create tries to bind it.
    async with container.database.sessions.begin() as session:
        principal = await container.identity.authenticate(session, admin.cookies['zhiheng_session'])
        await container.model_management.delete_model(session, principal, UUID(model_id))
        task = asyncio.create_task(admin.post('/api/agents', json=config(model_id)))
        await asyncio.sleep(0.05)
        assert not task.done()
    result = await asyncio.wait_for(task, 2)
    assert result.status_code == 404, result.text
    assert (await admin.get('/api/agents')).json()['total'] == 0


@pytest.mark.asyncio
async def test_publish_concurrent_with_model_disable_is_serialized(
    admin: httpx.AsyncClient, model_id: str, app: object
) -> None:
    application, _ = await provision(admin, model_id)
    agent = (await admin.post('/api/agents', json=config(model_id, application_id=application))).json()
    container = app.state.container
    async with container.database.sessions.begin() as session:
        principal = await container.identity.authenticate(session, admin.cookies['zhiheng_session'])
        await container.models.catalog.update(session, principal, UUID(model_id), {'enabled': False})
        task = asyncio.create_task(admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1}))
        await asyncio.sleep(0.05)
        assert not task.done()
    assert (await asyncio.wait_for(task, 2)).status_code == 404
    assert (await admin.get(f'/api/agents/{agent["id"]}')).json()['status'] == 'disabled'


@pytest.mark.asyncio
async def test_public_agent_reasoning_json_sse_and_revocation(
    admin: httpx.AsyncClient, model_id: str, app: object
) -> None:
    await admin.patch(f'/api/models/{model_id}', json={'upstream_model': 'reasoning'})
    application, _ = await provision(admin, model_id)
    agent = (await admin.post('/api/agents', json=config(model_id, application_id=application))).json()
    await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})
    endpoint = f'/v1/agents/{agent["id"]}/chat/completions'
    key = await issue_agent_key(admin, agent, scopes=['models:invoke', 'agents:invoke'], model_ids=[model_id])
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    assert [row['id'] for row in (await admin.get('/v1/models', headers=headers)).json()['data']] == [model_id]
    for stream in (False, True):
        response = await drive(
            app.state.container,
            asyncio.create_task(admin.post(endpoint, headers=headers, json=public_request(stream=stream))),
        )
        assert response.status_code == 200, response.text
        if stream:
            import json

            chunks = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: {')]
            assert ''.join(chunk['choices'][0]['delta'].get('reasoning_content', '') for chunk in chunks) == '先思考'
            assert response.text.endswith('data: [DONE]\n\n')
        else:
            assert response.json()['choices'][0]['message']['reasoning_content'] == '先思考'
    await admin.post(f'/api/agents/{agent["id"]}/disable', json={'expected_version': 2})
    assert (await admin.post(endpoint, headers=headers, json=public_request())).status_code == 404


@pytest.mark.asyncio
async def test_public_chat_caps_output_at_selected_model_limit(
    admin: httpx.AsyncClient, model_id: str, app: object, provider: ProviderServer
) -> None:
    _, key = await provision(admin, model_id)
    result = await drive(
        app.state.container,
        asyncio.create_task(
            admin.post(
                '/v1/chat/completions',
                headers={'Authorization': 'Bearer ' + key['api_key']},
                json={'model': model_id, 'messages': [{'role': 'user', 'content': 'q'}], 'max_tokens': 65},
            )
        ),
    )
    assert result.status_code == 200, result.text
    assert provider.requests[-1]['max_completion_tokens'] == 64


@pytest.mark.asyncio
async def test_hidden_public_agent_errors_are_identical(admin: httpx.AsyncClient, model_id: str) -> None:
    application, _ = await provision(admin, model_id)
    agent = (await admin.post('/api/agents', json=config(model_id, application_id=application))).json()
    await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})
    key = await issue_agent_key(admin, agent)
    await admin.post(f'/api/agents/{agent["id"]}/disable', json={'expected_version': 2})
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    body = public_request()
    missing = await admin.post(f'/v1/agents/{uuid4()}/chat/completions', headers=headers, json=body)
    unpublished = await admin.post(f'/v1/agents/{agent["id"]}/chat/completions', headers=headers, json=body)
    assert missing.status_code == unpublished.status_code == 404
    assert missing.json() == unpublished.json()


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['failed', 'interrupted', 'overflow'])
async def test_reasoning_partial_terminal_results_keep_bounded_utf8(
    admin: httpx.AsyncClient, model_id: str, app: object, outcome: str
) -> None:
    from collections.abc import AsyncIterator
    from datetime import timedelta

    from daip.application.execution.executor import InferenceExecutor
    from daip.modules.models.public import ModelBinding, ModelDelta, ModelMessage, ProviderError
    from daip.shared.time import utcnow

    container = app.state.container
    agent = (await admin.post('/api/agents', json=config(model_id))).json()
    preview = (
        await admin.post(
            f'/api/agents/{agent["id"]}/preview',
            json={'client_request_id': str(uuid4()), 'messages': [{'role': 'user', 'content': 'q'}]},
        )
    ).json()
    run_id = UUID(preview['id'])
    if outcome == 'interrupted':
        async with container.database.sessions.begin() as session:
            claim = await container.runs.claim(session, run_id, 3)
            await container.runs.start_provider(session, run_id, claim.attempt_id)
            await container.runs.project(session, run_id, claim.attempt_id, 'partial', '思考')
            run = await session.get(Run, run_id)
            run.lease_until = utcnow() - timedelta(seconds=1)

        await container.run_recovery.recover_expired()
    else:

        class Provider:
            async def stream(self, messages: tuple[ModelMessage, ...]) -> AsyncIterator[ModelDelta]:
                yield ModelDelta(text='partial', reasoning='思考')
                if outcome == 'overflow':
                    yield ModelDelta(reasoning='想' * (1024 * 1024))
                raise ProviderError

        async def factory(binding: ModelBinding) -> Provider:
            return Provider()

        await InferenceExecutor(
            sessions=container.database.sessions,
            runs=container.runs,
            usage=container.usage,
            chat=container.chat,
            provider_factory=factory,
            lease_seconds=3,
            timeout_seconds=2,
            assistant_agent=container.assistant_agent,
        ).execute(run_id)
    result = (await admin.get(f'/api/runs/{run_id}')).json()
    assert result['status'] == ('interrupted' if outcome == 'interrupted' else 'failed'), result
    assert result['text'] == 'partial' and result['reasoning'] == '思考'
    assert result['usage']['status'] == 'unknown'
    assert len(result['text'].encode()) + len(result['reasoning'].encode()) <= 2 * 1024 * 1024


@pytest.mark.asyncio
async def test_public_governance_precedes_knowledge_context(
    admin: httpx.AsyncClient, model_id: str, app: object, provider: object
) -> None:
    from tests.core.integration.test_knowledge_failures import ready_base

    application, _ = await provision(admin, model_id)
    base = await ready_base(admin, app, provider)
    provider.requests.clear()
    agent = (
        await admin.post(
            '/api/agents', json=config(model_id, application_id=application, knowledge_base_ids=[base['id']])
        )
    ).json()
    await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})
    key = await issue_agent_key(admin, agent)
    endpoint = f'/v1/agents/{agent["id"]}/chat/completions'
    body = public_request()
    assert (await admin.post(endpoint, headers={'Authorization': 'Bearer invalid'}, json=body)).status_code == 401
    other_app, _ = await provision(admin, model_id)
    other_agent = (await admin.post('/api/agents', json=config(model_id, application_id=other_app))).json()
    await admin.post(f'/api/agents/{other_agent["id"]}/enable', json={'expected_version': 1})
    other = await issue_agent_key(admin, other_agent)
    wrong = await admin.post(endpoint, headers={'Authorization': 'Bearer ' + other['api_key']}, json=body)
    assert wrong.status_code == 404
    plain = (await admin.post('/api/agents', json=config(model_id, application_id=application))).json()
    await admin.post(f'/api/agents/{plain["id"]}/enable', json={'expected_version': 1})
    limited = await issue_agent_key(admin, plain, rpm_limit=1)
    from daip.modules.developer.orm import KeyMinuteBucket
    from daip.shared.time import utcnow

    async with app.state.container.database.sessions.begin() as session:
        session.add(
            KeyMinuteBucket(key_id=UUID(limited['id']), minute=int(utcnow().timestamp()) // 60, requests=1, tokens=0)
        )
    quota = await admin.post(
        f'/v1/agents/{plain["id"]}/chat/completions',
        headers={'Authorization': 'Bearer ' + limited['api_key']},
        json=body,
    )
    assert quota.status_code == 429 and quota.json()['error']['code'] == 'rate_limit_exceeded'
    unavailable = await admin.post(
        endpoint,
        headers={'Authorization': 'Bearer ' + key['api_key']},
        json={field: value for field, value in body.items() if field != 'client_request_id'},
    )
    assert unavailable.status_code == 422 and unavailable.json()['error']['code'] == 'stable_request_id_required'
    missing_grant = await admin.post(
        endpoint,
        headers={'Authorization': 'Bearer ' + limited['api_key']},
        json={**body, 'client_request_id': str(uuid4())},
    )
    assert missing_grant.status_code == 404 and missing_grant.json()['error']['code'] == 'agent_not_found'
    assert provider.requests == []
    async with app.state.container.database.sessions() as session:
        assert (await session.scalars(select(Run).where(Run.resource_type == 'agent_invocation'))).all() == []


@pytest.mark.asyncio
async def test_concurrent_publish_and_skill_disable_have_no_deadlock(
    admin: httpx.AsyncClient, model_id: str, app: object
) -> None:
    from tests.core.integration.test_skills import install

    skill = await install(admin, 'publish-lock')
    application, _ = await provision(admin, model_id)
    agent = (
        await admin.post('/api/agents', json=config(model_id, application_id=application, skill_slugs=[skill['slug']]))
    ).json()
    container = app.state.container
    async with container.database.sessions.begin() as session:
        principal = await container.identity.authenticate(session, admin.cookies['zhiheng_session'])
        await container.skills.set_status(session, principal, UUID(skill['id']), status='disabled', expected_version=1)
        task = asyncio.create_task(admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1}))
        await asyncio.sleep(0.05)
        assert not task.done()
    response = await asyncio.wait_for(task, 2)
    assert response.status_code == 422 and response.json()['error']['code'] == 'skill_unavailable'
    await admin.patch(f'/api/skills/{skill["id"]}/status', json={'status': 'enabled', 'expected_version': 2})
    pair = await asyncio.wait_for(
        asyncio.gather(
            *(admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1}) for _ in range(2))
        ),
        2,
    )
    assert sorted(row.status_code for row in pair) == [200, 409]


@pytest.mark.asyncio
async def test_available_directory_excludes_unusable_configs_and_hides_prompt(
    admin: httpx.AsyncClient, model_id: str
) -> None:
    application, _ = await provision(admin, model_id)
    agent = (
        await admin.post('/api/agents', json=config(model_id, application_id=application, system_prompt='PRIVATE'))
    ).json()
    await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})
    directory = (await admin.get('/api/agents/available')).json()
    assert directory == [{'id': agent['id'], 'name': '研究助手', 'description': ''}]
    await admin.patch(f'/api/models/{model_id}', json={'max_output_tokens': 16})
    assert (await admin.get('/api/agents/available')).json() == []


@pytest.mark.asyncio
async def test_queue_freezes_model_connection_and_skill_audit(
    admin: httpx.AsyncClient, model_id: str, app: object, provider: object
) -> None:
    from daip.modules.agents.orm import AgentRunAudit

    agent = (
        await admin.post('/api/agents', json=config(model_id, system_prompt='FROZEN', skill_slugs=['document-summary']))
    ).json()
    body = {'client_request_id': str(uuid4()), 'messages': [{'role': 'user', 'content': 'q'}]}
    preview = (await admin.post(f'/api/agents/{agent["id"]}/preview', json=body)).json()
    model = (await admin.get('/api/models')).json()[0]
    await admin.patch(f'/api/models/{model_id}', json={'enabled': False, 'upstream_model': 'DONT_USE'})
    await admin.patch(
        f'/api/models/connections/{model["connection_id"]}', json={'enabled': False, 'api_key': 'rotated-secret'}
    )
    skills = (await admin.get('/api/skills/available')).json()
    skill = next(item for item in skills if item['slug'] == 'document-summary')
    await admin.patch(f'/api/skills/{skill["id"]}/status', json={'status': 'disabled', 'expected_version': 1})
    assert (
        await admin.post(f'/api/agents/{agent["id"]}/preview', json={**body, 'client_request_id': str(uuid4())})
    ).status_code == 404
    await execute_run(app.state.container, UUID(preview['id']))
    result = (await admin.get(f'/api/runs/{preview["id"]}')).json()
    assert result['status'] == 'failed', result
    assert result['usage']['input_tokens'] == 0 and not provider.requests
    async with app.state.container.database.sessions() as session:
        run = await session.get(Run, UUID(preview['id']))
        audit = await session.get(AgentRunAudit, UUID(preview['id']))
        assert audit.config['system_prompt'] == 'FROZEN' and audit.skills[0]['revision_id'] == skill['revision_id']
        assert audit.skills[0]['content_hash'] == skill['content_hash']
        assert audit.skills[0]['content'] == run.payload['messages'][1]['content']


@pytest.mark.asyncio
async def test_inactive_application_blocks_publish_but_allows_owner_draft_preview(
    admin: httpx.AsyncClient, model_id: str, app: object
) -> None:
    application, _ = await provision(admin, model_id)
    assert (await admin.post(f'/api/developer/applications/{application}/disable', json={})).status_code == 200
    agent = await admin.post('/api/agents', json=config(model_id, application_id=application))
    assert agent.status_code == 201, agent.text
    published = await admin.post(f'/api/agents/{agent.json()["id"]}/enable', json={'expected_version': 1})
    assert published.status_code == 409
    preview = await admin.post(
        f'/api/agents/{agent.json()["id"]}/preview',
        json={'client_request_id': str(uuid4()), 'messages': [{'role': 'user', 'content': 'q'}]},
    )
    assert preview.status_code == 202, preview.text
    await execute_run(app.state.container, UUID(preview.json()['id']))
    assert (await admin.get(f'/api/runs/{preview.json()["id"]}')).json()['status'] == 'completed'


@pytest.mark.asyncio
async def test_stale_agent_cas_precedes_changed_dependency_errors(admin: httpx.AsyncClient, model_id: str) -> None:
    application, _ = await provision(admin, model_id)
    agent = (await admin.post('/api/agents', json=config(model_id, application_id=application))).json()
    await admin.patch(
        f'/api/agents/{agent["id"]}', json=config(model_id, application_id=application, expected_version=1)
    )
    await admin.patch(f'/api/models/{model_id}', json={'enabled': False})
    for operation in ('update', 'publish'):
        response = (
            (await admin.patch(f'/api/agents/{agent["id"]}', json=config(model_id, expected_version=1)))
            if operation == 'update'
            else (await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1}))
        )
        assert response.status_code == 409 and response.json()['error']['code'] == 'agent_version_conflict', (
            response.text
        )


async def switch_current_skill_revision(app: object, skill: dict, replacement: dict) -> None:
    from daip.modules.skills.orm import Skill, SkillRevision

    container = app.state.container
    async with container.database.sessions.begin() as session:
        row = await session.get(Skill, UUID(skill['id']))
        revision = await session.get(SkillRevision, UUID(replacement['revision_id']))
        owner = await container.identity.principal_for_user(session, row.owner_id)
        payload = revision.content.replace(f'name: {replacement["slug"]}\n', f'name: {skill["slug"]}\n', 1).encode()
        draft = await container.skills.prepare(session, owner, payload, filename='SKILL.md')
        changed = await container.skills.confirm(session, owner, draft.draft_id)
        replacement.update(changed.model_dump(mode='json'))


@pytest.mark.asyncio
async def test_next_public_call_uses_latest_skill_revision_and_revocation_blocks_queued_run(
    admin: httpx.AsyncClient, model_id: str, app: object, provider: object
) -> None:
    from daip.modules.agents.orm import AgentRunAudit
    from daip.modules.agents.public import AgentPublicRequest
    from tests.core.integration.test_skills import install

    original = await install(admin, 'published-original', 'PUBLISHED SKILL CONTENT')
    current = await install(admin, 'future-current', 'CURRENT SKILL CONTENT')
    application, _ = await provision(admin, model_id)
    agent = (
        await admin.post(
            '/api/agents', json=config(model_id, application_id=application, skill_slugs=[original['slug']])
        )
    ).json()
    endpoint = f'/v1/agents/{agent["id"]}/chat/completions'
    assert (await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})).status_code == 200
    key = await issue_agent_key(admin, agent)
    await switch_current_skill_revision(app, original, current)
    body = {'messages': [{'role': 'user', 'content': 'q'}]}
    preview = await admin.post(f'/api/agents/{agent["id"]}/preview', json={**body, 'client_request_id': str(uuid4())})
    assert preview.status_code == 202, preview.text
    await execute_run(app.state.container, UUID(preview.json()['id']))
    assert 'CURRENT SKILL CONTENT' in provider.requests[-1]['messages'][0]['content']
    public = await drive(
        app.state.container,
        asyncio.create_task(
            admin.post(endpoint, headers={'Authorization': 'Bearer ' + key['api_key']}, json=public_request())
        ),
    )
    assert public.status_code == 200, public.text
    assert 'CURRENT SKILL CONTENT' in provider.requests[-1]['messages'][0]['content']
    async with app.state.container.database.sessions() as session:
        published_audit = await session.scalar(
            select(AgentRunAudit)
            .join(Run, Run.id == AgentRunAudit.run_id)
            .where(Run.resource_type == 'agent_invocation')
        )
        preview_audit = await session.get(AgentRunAudit, UUID(preview.json()['id']))
        assert str(published_audit.skills[0]['revision_id']) == current['revision_id']
        assert published_audit.skills[0]['content_hash'] == current['content_hash']
        assert str(preview_audit.skills[0]['revision_id']) == current['revision_id']
        assert preview_audit.skills[0]['content_hash'] == current['content_hash']
    reenabled = await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 2})
    assert reenabled.status_code == 200, reenabled.text
    queued, _, _ = await app.state.container.agent_runs.submit_public(
        key['api_key'], UUID(agent['id']), AgentPublicRequest(user='test-user', message='q'), uuid4()
    )
    updated = await admin.patch(
        f'/api/agents/{agent["id"]}',
        json=config(model_id, application_id=application, skill_slugs=[], expected_version=reenabled.json()['version']),
    )
    assert updated.status_code == 200, updated.text
    disabled = await admin.patch(
        f'/api/skills/{original["id"]}/status', json={'status': 'disabled', 'expected_version': 2}
    )
    assert disabled.status_code == 200, disabled.text
    prior_calls = len(provider.requests)
    await execute_run(app.state.container, queued.id)
    assert len(provider.requests) == prior_calls
    assert (await admin.get(f'/api/runs/{queued.id}')).json()['status'] == 'failed'
    async with app.state.container.database.sessions() as session:
        audit = await session.get(AgentRunAudit, queued.id)
        assert str(audit.skills[0]['revision_id']) == current['revision_id']
        assert audit.skills[0]['content_hash'] == current['content_hash']


@pytest.mark.asyncio
async def test_latest_skill_revision_capacity_applies_to_every_new_entry(
    admin: httpx.AsyncClient, model_id: str, app: object, provider: object
) -> None:
    from tests.core.integration.test_skills import install

    original = await install(admin, 'published-small', 'SMALL FROZEN CONTENT')
    oversized = await install(admin, 'future-large', 'x' * 32768)
    application, _ = await provision(admin, model_id)
    agent = (
        await admin.post(
            '/api/agents', json=config(model_id, application_id=application, skill_slugs=[original['slug']])
        )
    ).json()
    assert (await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 1})).status_code == 200
    key = await issue_agent_key(admin, agent)
    await switch_current_skill_revision(app, original, oversized)
    body = {'messages': [{'role': 'user', 'content': 'q'}]}
    preview = await admin.post(f'/api/agents/{agent["id"]}/preview', json={**body, 'client_request_id': str(uuid4())})
    assert preview.status_code == 422 and preview.json()['error']['code'] == 'skill_context_too_long'
    republish = await admin.post(f'/api/agents/{agent["id"]}/enable', json={'expected_version': 2})
    assert republish.status_code == 422 and republish.json()['error']['code'] == 'skill_context_too_long'
    response = await drive(
        app.state.container,
        asyncio.create_task(
            admin.post(
                f'/v1/agents/{agent["id"]}/chat/completions',
                headers={'Authorization': 'Bearer ' + key['api_key']},
                json=public_request(),
            )
        ),
    )
    assert response.status_code == 422 and response.json()['error']['code'] == 'skill_context_too_long', response.text
    assert not provider.requests


pytestmark = pytest.mark.usefixtures('member_agent_work_permissions')
