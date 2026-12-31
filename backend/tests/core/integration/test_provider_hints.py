"""Exercise real model transports and run projections without external accounts."""

import asyncio
import json
from uuid import UUID, uuid4

import httpx
import httpx2
import pytest
from fastapi import FastAPI

from daip.worker.execution import execute_run
from tests.core.billing_support import enable_free_billing
from tests.core.integration.test_agents import issue_agent_key, public_request
from tests.core.integration.test_assistant_conversations import assistant, conversation, submit
from tests.core.integration.test_chat_runs import admit
from tests.core.integration.test_public_protocol import drive, provision
from tests.core.integration.test_work_agent_execution import consume, turn
from tests.core.integration.test_workspace_conversation import create_task
from tests.core.unit.test_provider_diagnostics import mock_transport

PRIVATE = 'private-upstream-key-and-body'
CASES = [
    (
        'ws-test.cn-beijing.maas.aliyuncs.com',
        400,
        {'code': 'Arrearage', 'message': PRIVATE},
        'provider_insufficient_balance',
        '欠费',
        502,
    ),
    (
        'zhenze-huhehaote.cmecloud.cn',
        429,
        {'type': 'rate_limit_error', 'message': '该 API Key 本月 Token 配额已用尽。'},
        'provider_quota_exhausted',
        '本月',
        502,
    ),
    (
        'provider.invalid',
        429,
        {'message': PRIVATE + '. Details:TPM limit reached.'},
        'provider_rate_limited',
        '每分钟 Token 数',
        429,
    ),
]


async def configured(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, host: str, status: int, body: dict
) -> tuple[str, list[httpx2.Request]]:
    async def catalog(_client: httpx.AsyncClient, _url: str) -> tuple[int, object]:
        return 200, {'data': [{'id': 'sample'}]}

    monkeypatch.setattr('daip.modules.models.adapters.catalog._read', catalog)
    calls = mock_transport(monkeypatch, lambda _: httpx2.Response(status, json={'error': body}))
    connection = await admin.post(
        '/api/models/connections', json={'name': 'QA', 'base_url': f'https://{host}/v1', 'api_key': PRIVATE}
    )
    assert connection.status_code == 201, connection.text
    model = await admin.post(
        '/api/models',
        json={
            'connection_id': connection.json()['id'],
            'name': 'sample',
            'upstream_model': 'sample',
            'max_output_tokens': 4096,
        },
    )
    assert model.status_code == 201, model.text
    return model.json()['id'], calls


def check(error: dict, code: str, fragment: str) -> None:
    assert error['code'] == code, error
    assert fragment in error['message']
    assert PRIVATE not in str(error)


@pytest.mark.parametrize('host,status,body,code,fragment,http_status', CASES)
async def test_console_errors_and_no_second_charge(
    admin: httpx.AsyncClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    status: int,
    body: dict,
    code: str,
    fragment: str,
    http_status: int,
) -> None:
    model, calls = await configured(admin, monkeypatch, host, status, body)
    container = app.state.container
    await enable_free_billing(admin)
    for action in ('test', 'trial'):
        payload = {'client_request_id': str(uuid4())}
        if action == 'trial':
            payload['prompt'] = 'hello'
        admitted = await admin.post(f'/api/models/{model}/{action}', json=payload)
        assert admitted.status_code == 202, admitted.text
        run_id = admitted.json()['id']
        await execute_run(container, UUID(run_id))
        check((await admin.get(f'/api/runs/{run_id}')).json()['error'], code, fragment)
    _, chat = await admit(admin, model)
    await execute_run(container, UUID(chat['id']))
    snapshot = await admin.get(f'/api/runs/{chat["id"]}')
    check(snapshot.json()['error'], code, fragment)
    events = await admin.get(f'/api/runs/{chat["id"]}/events')
    assert fragment in events.text and PRIVATE not in events.text
    agent = await assistant(admin, model)
    preview = await admin.post(
        f'/api/agents/{agent["id"]}/preview',
        json={'client_request_id': str(uuid4()), 'messages': [{'role': 'user', 'content': 'hello'}]},
    )
    assert preview.status_code == 202, preview.text
    preview_id = preview.json()['id']
    await execute_run(container, UUID(preview_id))
    check((await admin.get(f'/api/runs/{preview_id}')).json()['error'], code, fragment)
    thread = await conversation(admin, agent['id'])
    run = await submit(admin, agent['id'], thread['id'], 'hello')
    await execute_run(container, UUID(run['id']))
    detail = await admin.get(f'/api/agents/{agent["id"]}/conversations/{thread["id"]}')
    check(detail.json()['turns'][0]['run']['error'], code, fragment)
    task = await create_task(admin, model, 'hello')
    work = await turn(admin, task, 'hello', initial=True)
    await consume(app)
    path = f'/api/work/tasks/{task["id"]}'
    result = await admin.get(path + '/runs/' + work['id'])
    check(result.json()['error'], code, fragment)
    check((await admin.get(path)).json()['messages'][-1]['error'], code, fragment)
    usage = (await admin.get('/api/usage')).json()
    assert usage['used_tokens'] == usage['reserved_tokens'] == 0
    assert len(calls) == 6
    assert all(call.url.host == host for call in calls)

    # The model-save path may probe a chat model that the listing omits.
    async def omitted(_client: httpx.AsyncClient, _url: str) -> tuple[int, object]:
        return 200, {'data': []}

    monkeypatch.setattr('daip.modules.models.adapters.catalog._read', omitted)
    failed_edit = await admin.patch('/api/models/' + model, json={'upstream_model': 'sample-2'})
    assert failed_edit.status_code == http_status
    check(failed_edit.json()['error'], 'model_validation_rate_limited' if http_status == 429 else code, fragment)
    assert len(calls) == 7


@pytest.mark.parametrize('host,status,body,code,fragment,http_status', CASES)
@pytest.mark.parametrize('endpoint', ['chat', 'agent', 'responses'])
async def test_json_and_stream_keep_the_same_provider_error(
    admin: httpx.AsyncClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    status: int,
    body: dict,
    code: str,
    fragment: str,
    http_status: int,
    endpoint: str,
) -> None:
    model, calls = await configured(admin, monkeypatch, host, status, body)
    application, key = await provision(admin, model)
    path = '/v1/chat/completions'
    if endpoint == 'agent':
        agent = await assistant(admin, model, application_id=application)
        key = await issue_agent_key(admin, agent)
        path = f'/v1/agents/{agent["id"]}/chat/completions'
    elif endpoint == 'responses':
        path = '/v1/responses'
    for stream in (False, True):
        payload = {'model': model, 'messages': [{'role': 'user', 'content': 'hello'}], 'stream': stream}
        if endpoint == 'agent':
            payload = public_request('hello', stream=stream)
        elif endpoint == 'responses':
            payload = {'model': model, 'input': 'hello', 'stream': stream}
        response = await drive(
            app.state.container,
            asyncio.create_task(admin.post(path, json=payload, headers={'Authorization': f'Bearer {key["api_key"]}'})),
        )
        assert PRIVATE not in response.text
        if stream:
            assert response.status_code == 200, response.text
            last = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: {')][-1]
            if endpoint == 'responses':
                assert last['type'] == 'response.failed'
                last = last['response']
            check(last['error'], code, fragment)
            assert 'data: [DONE]' not in response.text
        else:
            assert response.status_code == http_status, response.text
            check(response.json()['error'], code, fragment)
            assert response.json()['error']['type'] == ('rate_limit_error' if http_status == 429 else 'server_error')
    assert len(calls) == 2
