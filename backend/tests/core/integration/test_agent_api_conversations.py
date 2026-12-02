"""The public assistant API uses the same durable memory as web conversations."""

import asyncio
import json
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from tests.core.chat_support import wire_messages
from tests.core.integration.test_agents import issue_agent_key
from tests.core.integration.test_assistant_langchain import assistant, execute
from tests.core.integration.test_public_protocol import drive, provision
from tests.core.provider import ProviderServer
from zhiheng.bootstrap.settings import Settings
from zhiheng.modules.agents.orm import AgentRunAudit, AssistantConversation, AssistantSummary
from zhiheng.modules.billing.orm import Invocation
from zhiheng.runtime.orm import Run
from zhiheng.shared.time import utcnow
from zhiheng.worker.execution import execute_run


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return Settings.model_validate(
        {
            **settings.model_dump(),
            'chat_summary_trigger_tokens': 512,
            'chat_summary_keep_tokens': 128,
        }
    )


async def test_api_conversation_reuses_history_and_keeps_owners_isolated(
    admin: httpx.AsyncClient,
    app: FastAPI,
    model_id: str,
    provider: ProviderServer,
) -> None:
    application, _ = await provision(admin, model_id)
    agent = await assistant(admin, model_id, application_id=application)
    aid = agent['id']
    key = await issue_agent_key(admin, agent)
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    path = f'/v1/agents/{aid}/chat/completions'
    first = {'user': 'customer-one', 'message': 'FIRST QUESTION', 'client_request_id': str(uuid4())}
    old = await admin.post(path, headers=headers, json={'messages': [{'role': 'user', 'content': 'hello'}]})
    assert old.status_code == 400 and old.json()['error']['code'] == 'invalid_request', old.text
    result = await drive(app.state.container, asyncio.create_task(admin.post(path, headers=headers, json=first)))
    assert result.status_code == 200, result.text
    cid = result.json()['conversation_id']
    repeated = await admin.post(path, headers=headers, json=first)
    assert repeated.status_code == 200 and repeated.json()['id'] == result.json()['id']
    assert repeated.json()['conversation_id'] == cid
    second = {
        **first,
        'conversation_id': cid,
        'message': 'SECOND QUESTION',
        'client_request_id': str(uuid4()),
        'stream': True,
    }
    foreign = await admin.post(path, headers=headers, json={**second, 'user': 'customer-two'})
    assert foreign.status_code == 404, foreign.text
    assert (await admin.get(f'/api/agents/{aid}/conversations')).json() == []
    assert (await admin.get(f'/api/agents/{aid}/conversations/{cid}')).status_code == 404
    streamed = await drive(app.state.container, asyncio.create_task(admin.post(path, headers=headers, json=second)))
    assert streamed.headers['content-type'].startswith('text/event-stream'), streamed.text
    pieces = [line[6:] for line in streamed.text.splitlines() if line.startswith('data: ')]
    assert pieces[-1] == '[DONE]'
    assert all(json.loads(piece)['conversation_id'] == cid for piece in pieces[:-1])
    assert wire_messages(provider) == [
        ('user', 'FIRST QUESTION'),
        ('assistant', '你好'),
        ('user', 'SECOND QUESTION'),
    ]
    assert len(provider.requests) == 2

    observed = await admin.post(
        path,
        headers=headers,
        json={**second, 'stream_options': {'include_progress': True, 'include_usage': True}},
    )
    assert observed.status_code == 200, observed.text
    assert 'event: progress\ndata: {"phase":"generation","status":"completed"}' in observed.text
    pieces = [line[6:] for line in observed.text.splitlines() if line.startswith('data: ')]
    assert pieces[-1] == '[DONE]'
    usage = json.loads(pieces[-2])
    assert usage['conversation_id'] == cid and usage['choices'] == []
    assert usage['usage'] == {'prompt_tokens': 8, 'completion_tokens': 2, 'total_tokens': 10}
    assert len(provider.requests) == 2
    status = await admin.get(
        f'/v1/agents/{aid}/requests/{second["client_request_id"]}', headers=headers, params={'user': first['user']}
    )
    assert status.status_code == 200, status.text
    assert status.json()['run']['text'] == '你好'


@pytest.mark.parametrize('running', [False, True])
async def test_api_round_stops_only_the_original_key_and_user(  # noqa: PLR0915 - exercise the whole request lifecycle
    admin: httpx.AsyncClient, app: FastAPI, model_id: str, provider: ProviderServer, running: bool
) -> None:
    if running:
        changed = await admin.patch(f'/api/models/{model_id}', json={'upstream_model': 'reasoning-silent'})
        assert changed.status_code == 200, changed.text
    application, _ = await provision(admin, model_id)
    agent = await assistant(admin, model_id, application_id=application)
    key = await issue_agent_key(admin, agent)
    other_key = await issue_agent_key(admin, agent)
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    other_headers = {'Authorization': 'Bearer ' + other_key['api_key']}
    base = f'/v1/agents/{agent["id"]}'
    rid = str(uuid4())
    body = {'user': 'customer-one', 'message': '取消这一轮', 'stream': running}
    endpoint = base + '/chat/completions'
    lookup = base + f'/requests/{rid}'
    user = {'user': body['user']}
    container = app.state.container
    async with asyncio.TaskGroup() as group:
        response = group.create_task(admin.post(endpoint, headers={**headers, 'Idempotency-Key': rid}, json=body))
        async with asyncio.timeout(8):
            while True:
                state = await admin.get(lookup, headers=headers, params=user)
                if state.status_code != 404:
                    break
                await asyncio.sleep(0.05)
        assert state.status_code == 200, state.text
        assert state.headers['Cache-Control'] == 'no-store'
        details = state.json()
        assert details['phase'] == 'generation' and details['status'] == 'pending'
        assert details['client_request_id'] == rid and details['run']['text'] == ''
        run_id = UUID(details['run']['id'])
        if running:
            worker = group.create_task(execute_run(container, run_id))
            async with asyncio.timeout(3):
                while not provider.requests:  # noqa: ASYNC110 - observe the HTTP provider fixture
                    await asyncio.sleep(0.01)
        for auth, viewer in ((other_headers, user), (headers, {'user': 'customer-two'})):
            assert (await admin.get(lookup, headers=auth, params=viewer)).status_code == 404
            assert (await admin.post(lookup + '/cancel', headers=auth, json=viewer)).status_code == 404
        stop = await admin.post(lookup + '/cancel', headers=headers, json=user)
        assert stop.status_code == 200, stop.text
        assert stop.json()['status'] == ('cancel_requested' if running else 'cancelled')
        assert stop.json()['run']['text'] == ''
        if running:
            await asyncio.wait_for(worker, 3)
        result = await asyncio.wait_for(response, 5)
        if running:
            assert result.headers['content-type'].startswith('text/event-stream')
            assert '"code":"agent_request_cancelled"' in result.text and '[DONE]' not in result.text
        else:
            assert result.status_code == 409 and result.json()['error']['code'] == 'agent_request_cancelled', (
                result.text
            )
            assert not provider.requests
    repeated = await admin.post(lookup + '/cancel', headers=headers, json=user)
    assert repeated.status_code == 200 and repeated.json()['status'] == 'cancelled', repeated.text
    assert repeated.json()['run']['id'] == str(run_id)
    status = await admin.get(lookup, headers=headers, params=user)
    assert status.json() == repeated.json()
    if not running:
        assert (await admin.get('/api/usage')).json()['reserved_tokens'] == 0


async def test_api_history_scopes_and_deletion_are_bound_to_the_application_and_user(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    application, _ = await provision(admin, model_id)
    agent = await assistant(admin, model_id, application_id=application)
    invocation_key = await issue_agent_key(admin, agent)
    read_key = await issue_agent_key(admin, agent, scopes=['agents:invoke', 'agents:history_read'])
    delete_key = await issue_agent_key(admin, agent, scopes=['agents:invoke', 'agents:history_delete'])

    def auth(key: dict) -> dict[str, str]:
        return {'Authorization': 'Bearer ' + key['api_key']}

    base = f'/v1/agents/{agent["id"]}'
    text = '历史内容'
    body = {'user': 'customer-one', 'message': text, 'client_request_id': str(uuid4())}
    path = base + '/chat/completions'
    reply = await drive(
        app.state.container, asyncio.create_task(admin.post(path, headers=auth(invocation_key), json=body))
    )
    assert reply.status_code == 200, reply.text
    cid = reply.json()['conversation_id']
    listing = base + '/conversations'
    detail = f'{listing}/{cid}'
    user = {'user': body['user']}
    assert (await admin.get(listing, headers=auth(invocation_key), params=user)).status_code == 403
    assert (await admin.get(detail, headers=auth(delete_key), params=user)).status_code == 403
    other_application, _ = await provision(admin, model_id)
    other_agent = await assistant(admin, model_id, application_id=other_application)
    other_key = await issue_agent_key(admin, other_agent, scopes=['agents:invoke', 'agents:history_read'])
    assert (await admin.get(detail, headers=auth(other_key), params=user)).status_code == 404
    listed = await admin.get(listing, headers=auth(read_key), params=user)
    assert listed.status_code == 200 and [row['id'] for row in listed.json()] == [cid], listed.text
    found = await admin.get(detail, headers=auth(read_key), params=user)
    assert found.status_code == 200, found.text
    (turn,) = found.json()['turns']
    assert turn['user_message'] == text and turn['assistant_message'] == '你好'
    assert 'run' not in turn and 'sources' not in turn
    other = {'user': 'customer-two'}
    assert (await admin.get(listing, headers=auth(read_key), params=other)).json() == []
    assert (await admin.get(listing, headers=auth(read_key), params={**other, 'before': cid})).status_code == 404
    assert (await admin.get(detail, headers=auth(read_key), params=other)).status_code == 404
    version = found.json()['conversation']['version']
    assert (
        await admin.delete(detail, headers=auth(read_key), params={**user, 'expected_version': version})
    ).status_code == 403
    assert (
        await admin.delete(detail, headers=auth(delete_key), params={**other, 'expected_version': version})
    ).status_code == 404
    assert (
        await admin.delete(detail, headers=auth(delete_key), params={**user, 'expected_version': version + 1})
    ).status_code == 409
    deleted = await admin.delete(detail, headers=auth(delete_key), params={**user, 'expected_version': version})
    assert deleted.status_code == 204, deleted.text
    assert (await admin.get(listing, headers=auth(read_key), params=user)).json() == []
    assert (await admin.get(detail, headers=auth(read_key), params=user)).status_code == 404
    replay = await admin.post(path, headers=auth(invocation_key), json=body)
    assert replay.status_code == 404, replay.text


@pytest.mark.parametrize('rpm_limit', [None, 1], ids=['concurrency', 'rpm'])
async def test_api_conversation_uses_same_summary_and_charges_its_original_key(
    admin: httpx.AsyncClient,
    app: FastAPI,
    model_id: str,
    provider: ProviderServer,
    monkeypatch: pytest.MonkeyPatch,
    rpm_limit: int | None,
) -> None:
    from sqlalchemy import select

    application, _ = await provision(admin, model_id)
    agent = await assistant(admin, model_id, application_id=application)
    clock = utcnow()
    monkeypatch.setattr('zhiheng.modules.developer.limits.utcnow', lambda: clock)
    key = await issue_agent_key(admin, agent, concurrency_limit=1, rpm_limit=rpm_limit)
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    path = f'/v1/agents/{agent["id"]}/chat/completions'
    first = {'user': 'customer-one', 'message': 'A' * 600, 'client_request_id': str(uuid4())}
    first_reply = await drive(app.state.container, asyncio.create_task(admin.post(path, headers=headers, json=first)))
    assert first_reply.status_code == 200, first_reply.text
    cid = UUID(first_reply.json()['conversation_id'])
    clock += timedelta(minutes=1)
    second = {**first, 'message': 'B' * 600, 'conversation_id': str(cid), 'client_request_id': str(uuid4())}
    async with asyncio.TaskGroup() as group:
        response = group.create_task(admin.post(path, headers=headers, json=second))
        async with asyncio.timeout(8):
            while True:
                async with app.state.container.database.sessions() as session:
                    run = await session.scalar(select(Run.id).where(Run.status == 'pending'))
                if run is not None:
                    break
                await asyncio.sleep(0.01)
        assert not response.done()
        concurrent = await admin.post(path, headers=headers, json={**second, 'client_request_id': str(uuid4())})
        assert concurrent.status_code == 409, concurrent.text
        independent = {'user': 'customer-two', 'message': 'Independent', 'client_request_id': str(uuid4())}
        limited = await admin.post(path, headers=headers, json=independent)
        assert limited.status_code == 429 and limited.json()['error']['code'] == 'rate_limit_exceeded', limited.text
        retry_after = 1 if rpm_limit is None else 60 - int(clock.timestamp()) % 60
        assert limited.headers['Retry-After'] == str(retry_after)
        await execute(app, str(run))
        second_reply = await asyncio.wait_for(response, 10)
    assert second_reply.status_code == 200, second_reply.text
    async with app.state.container.database.sessions() as session:
        link = await session.get(AssistantSummary, run)
        assert link is not None and link.conversation_id == cid
        audit = await session.get(AgentRunAudit, run)
        assert audit is not None and audit.execution['summary_used']
        row = await session.get(AssistantConversation, cid)
        assert row is not None and row.memory_run_id == run
        usage = await session.scalar(select(Invocation).where(Invocation.run_id == link.run_id))
        assert usage is not None and usage.key_id == UUID(key['id'])
    assert len(provider.requests) == 3
    clock += timedelta(minutes=1)
    admitted = await drive(
        app.state.container, asyncio.create_task(admin.post(path, headers=headers, json=independent))
    )
    assert admitted.status_code == 200, admitted.text
