"""Public assistant conversations run their own tools and meter each model call under the original key."""

import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from sqlalchemy import select

from daip.infrastructure.sandbox import SandboxCommandResult, SandboxFile
from daip.modules.agents.public import AgentPublicRequest
from daip.modules.billing.orm import Invocation
from daip.modules.developer.orm import KeyMinuteBucket
from daip.runtime.contracts import RunSnapshot
from daip.runtime.orm import Run
from daip.worker.execution import execute_run
from tests.core.integration.test_agents import issue_agent_key, public_request
from tests.core.integration.test_assistant_conversations import assistant
from tests.core.integration.test_public_protocol import drive, provision
from tests.core.integration.test_run_stream import tcp_server as tcp_server  # noqa: PLC0414 - shared fixture
from tests.core.integration.test_work_agent_execution import SANDBOX_VARIABLES, leases_for, workspace_model
from tests.core.integration.test_work_agent_execution import (
    workspace_provider as workspace_provider,  # noqa: PLC0414
)
from tests.core.integration.test_work_agent_execution import (
    workspace_settings as workspace_settings,  # noqa: PLC0414
)
from tests.core.integration.test_workspace_skill_execution import SLUG, install_package
from tests.core.permission_support import account, grants
from tests.core.workspace_provider import WorkspaceProvider


async def assert_metering(app: FastAPI, key: dict, application: str, kinds: set[str], requests: int) -> None:
    async with app.state.container.database.sessions() as session:
        rows = (
            await session.execute(
                select(Invocation, Run.resource_type)
                .join(Run, Run.id == Invocation.run_id)
                .where(Invocation.key_id == UUID(key['id']))
            )
        ).all()
        assert {kind for _, kind in rows} == kinds
        assert len(rows) == requests
        assert all(item.application_id == UUID(application) and item.source == 'agent_invocation' for item, _ in rows)
        assert all((item.input_tokens, item.output_tokens) == (17, 3) for item, _ in rows)
        buckets = await session.scalars(select(KeyMinuteBucket).where(KeyMinuteBucket.key_id == UUID(key['id'])))
        assert sum(bucket.requests for bucket in buckets) == 1


async def test_api_time_tool_no_script_permission_and_one_key_slot(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = await workspace_model(admin, workspace_provider, 'assistant-clock')
    workspace_provider.requests.clear()
    monkeypatch.setattr(
        'daip.application.agents.tool_provider.utcnow', lambda: datetime(2026, 12, 16, 17, 2, 3, tzinfo=UTC)
    )

    def reply(body: dict) -> dict:
        outputs = [m for m in body['messages'] if m['role'] == 'tool']
        if not outputs:
            assert {tool['function']['name'] for tool in body['tools']} == {'get_current_time'}
            return WorkspaceProvider.tool('get_current_time', {}, 'clock')
        assert not body.get('tools')
        now = json.loads(outputs[0]['content'])
        assert now == {'current_datetime': '2026-12-17T01:02:03+08:00', 'timezone': 'Asia/Shanghai'}
        return {'role': 'assistant', 'content': '北京时间 01:02:03'}

    monkeypatch.setattr(workspace_provider, 'response', reply)
    permissions = (
        grants('platform:agents', 'use', 'create', 'publish')
        | grants('platform:skills', 'use', 'create')
        | grants('platform:developer', 'create', 'key_create', 'invoke')
    )
    async with account(admin, app, *permissions) as (client, _, _):
        application = (await client.post('/api/developer/applications', json={'name': 'Clock'})).json()['id']
        await install_package(client)
        agent = await assistant(client, model, application_id=application, skill_slugs=[SLUG])
        key = await issue_agent_key(client, agent, concurrency_limit=1, rpm_limit=1)
        headers = {'Authorization': 'Bearer ' + key['api_key']}
        path = f'/v1/agents/{agent["id"]}/chat/completions'
        body = public_request('现在几点？')
        response = await drive(app.state.container, asyncio.create_task(client.post(path, headers=headers, json=body)))
        assert response.status_code == 200, response.text
        data = response.json()
        assert data['choices'][0]['message']['content'] == '北京时间 01:02:03'
        assert data['usage'] == {'prompt_tokens': 34, 'completion_tokens': 6, 'total_tokens': 40}
        assert 'skill_execution' not in data and 'tool_calls' not in data['choices'][0]['message']
        replay = await client.post(path, headers=headers, json=body)
        assert replay.json() == data and len(workspace_provider.requests) == 2
        limited = await client.post(path, headers=headers, json=public_request())
        assert limited.status_code == 429
        assert await leases_for(app) == []
        await assert_metering(app, key, application, {'agent_invocation', 'assistant_tool_model'}, 2)


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.skipif(not all(os.getenv(key) for key in SANDBOX_VARIABLES), reason='Real OpenSandbox opt-in is required')
async def test_api_tool_chain_returns_only_own_artifact(  # noqa: PLR0915
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
) -> None:
    model = await workspace_model(admin, workspace_provider, 'assistant-script')
    application, _ = await provision(admin, model)
    await install_package(admin)
    agent = await assistant(admin, model, application_id=application, skill_slugs=[SLUG])
    key = await issue_agent_key(admin, agent, concurrency_limit=1, rpm_limit=1)
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    other = await issue_agent_key(
        admin, agent, scopes=['agents:invoke', 'agents:history_read', 'agents:history_delete']
    )
    workspace_provider.requests.clear()
    root = f'/v1/agents/{agent["id"]}'
    path = root + '/chat/completions'
    body = public_request('按当前时间生成报告', stream=stream)
    if stream:
        body['stream_options'] = {'include_usage': True, 'include_progress': True}

    def reply(request: dict) -> dict:
        outputs = [m for m in request['messages'] if m['role'] == 'tool']
        if not outputs:
            assert {tool['function']['name'] for tool in request['tools']} == {'get_current_time', 'run_skill_script'}
            return WorkspaceProvider.tool('get_current_time', {}, 'clock')
        if len(outputs) == 1:
            assert json.loads(outputs[0]['content'])['timezone'] == 'Asia/Shanghai'
            return WorkspaceProvider.tool('run_skill_script', {'skill': SLUG, 'script': 'scripts/report.py'}, 'report')
        assert 'report created' in outputs[1]['content']
        return {'role': 'assistant', 'content': '已生成报告。'}

    monkeypatch.setattr(workspace_provider, 'response', reply)
    response = await drive(app.state.container, asyncio.create_task(admin.post(path, headers=headers, json=body)))
    assert response.status_code == 200, response.text
    if stream:
        frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: {')]
        assert response.text.endswith('data: [DONE]\n\n')
        assert any(
            frame.get('phase') == 'generation' and frame.get('skill_execution') == 'completed' for frame in frames
        )
        assert (
            ''.join(item['choices'][0]['delta'].get('content', '') for item in frames if item.get('choices'))
            == '已生成报告。'
        )
        result, usage = frames[-2], frames[-1]['usage']
        assert result['choices'][0]['finish_reason'] == 'stop'
    else:
        result = response.json()
        assert result['choices'][0]['message']['content'] == '已生成报告。'
        usage = result['usage']
    assert usage == {'prompt_tokens': 51, 'completion_tokens': 9, 'total_tokens': 60}
    assert result['skill_execution'] == 'completed'
    (artifact,) = result['output_files']
    assert set(artifact) == {'file_id', 'original_filename', 'size', 'mime'}
    assert artifact['original_filename'] == 'report.txt'
    assert 'run_skill_script' not in response.text and 'tool_calls' not in response.text
    replay = await admin.post(path, headers=headers, json=body)
    assert replay.status_code == 200 and artifact['file_id'] in replay.text
    assert len(workspace_provider.requests) == 3
    assert len(await leases_for(app)) == 1
    await assert_metering(
        app, key, application, {'agent_invocation', 'assistant_skill_model', 'assistant_tool_model'}, 3
    )
    params = {'user': body['user']}
    status = root + '/requests/' + str(body['client_request_id'])
    receipt = (await admin.get(status, headers=headers, params=params)).json()
    assert receipt['run']['text'] == '已生成报告。'
    assert receipt['output_files'] == [artifact] and receipt['usage'] == usage
    assert receipt['skill_execution'] == 'completed'
    download = status + '/files/' + artifact['file_id'] + '/download'
    file = await admin.get(download, headers=headers, params=params)
    assert file.status_code == 200 and file.content == b'result=42'
    assert (await admin.get(download, headers=headers, params={'user': 'other'})).status_code == 404
    denied = await admin.get(download, headers={'Authorization': 'Bearer ' + other['api_key']}, params=params)
    assert denied.status_code == 404
    wrong_file = download.replace(artifact['file_id'], str(uuid4()))
    assert (await admin.get(wrong_file, headers=headers, params=params)).status_code == 404
    partial = await admin.get(download, headers={**headers, 'Range': 'bytes=0-5'}, params=params)
    assert partial.status_code == 206 and partial.content == b'result'
    history_headers = {'Authorization': 'Bearer ' + other['api_key']}
    history = root + '/conversations/' + result['conversation_id']
    detail = (await admin.get(history, headers=history_headers, params=params)).json()
    assert detail['turns'][0]['assistant_message'] == '已生成报告。'
    version = detail['conversation']['version']
    deleted = await admin.delete(history, headers=history_headers, params={**params, 'expected_version': version})
    assert deleted.status_code == 204
    assert (await admin.get(download, headers=headers, params=params)).status_code == 404


async def test_api_script_outside_bound_package_is_rejected(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = await workspace_model(admin, workspace_provider, 'assistant-script')
    application, _ = await provision(admin, model)
    await install_package(admin)
    agent = await assistant(admin, model, application_id=application, skill_slugs=[SLUG])
    key = await issue_agent_key(admin, agent)
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    path = f'/v1/agents/{agent["id"]}/chat/completions'

    def reply(body: dict) -> dict:
        if body['messages'][-1]['role'] == 'tool':
            assert 'error' in json.loads(body['messages'][-1]['content'])
            return {'role': 'assistant', 'content': '技能执行失败。'}
        return WorkspaceProvider.tool('run_skill_script', {'skill': 'unbound', 'script': 'scripts/report.py'}, 'script')

    monkeypatch.setattr(workspace_provider, 'response', reply)
    invalid = await admin.post(path, headers=headers, json=public_request(tools=[{'name': 'run_skill_script'}]))
    assert invalid.status_code == 400
    accepted = asyncio.create_task(admin.post(path, headers=headers, json=public_request()))
    response = await drive(app.state.container, accepted)
    assert response.status_code == 200 and response.json()['skill_execution'] == 'failed', response.text
    assert response.json()['usage']['total_tokens'] == 40
    assert not await leases_for(app)


async def test_api_revoked_key_while_provisioning_cannot_start_script(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = await workspace_model(admin, workspace_provider, 'assistant-script')
    application, _ = await provision(admin, model)
    await install_package(admin)
    agent = await assistant(admin, model, application_id=application, skill_slugs=[SLUG])
    key = await issue_agent_key(admin, agent)
    sandbox = AsyncMock()
    sandbox.id = 'revoked-before-execution'

    async def provision_then_revoke(*args: object, **kwargs: object) -> AsyncMock:
        revoked = await admin.post(f'/api/developer/applications/{application}/keys/{key["id"]}/revoke', json={})
        assert revoked.status_code == 200
        return sandbox

    container = app.state.container
    monkeypatch.setattr(container.assistant_agent.scripts.sandbox, 'create', provision_then_revoke)
    monkeypatch.setattr(
        workspace_provider,
        'response',
        lambda _: WorkspaceProvider.tool('run_skill_script', {'skill': SLUG, 'script': 'scripts/report.py'}, 'report'),
    )
    body = AgentPublicRequest.model_validate(public_request())
    assert body.client_request_id
    run, _, _ = await container.agent_runs.submit_public(
        key['api_key'], UUID(agent['id']), body, body.client_request_id
    )
    assert isinstance(run, RunSnapshot)
    await execute_run(container, run.id)
    sandbox.execute.assert_not_awaited()
    sandbox.close.assert_awaited_once()
    (lease,) = await leases_for(app)
    assert lease.status == 'closed'
    async with container.database.sessions() as session:
        final = await container.runs.projection(session, run.id)
        assert final.status == 'failed' and final.error and final.error.code == 'invalid_api_key'


async def test_api_clock_followup_respects_token_limit(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = await workspace_model(admin, workspace_provider, 'assistant-clock')
    workspace_provider.requests.clear()
    application, _ = await provision(admin, model)
    agent = await assistant(admin, model, application_id=application)
    key = await issue_agent_key(admin, agent, tpm_limit=150)
    monkeypatch.setattr(workspace_provider, 'response', lambda _: WorkspaceProvider.tool('get_current_time', {}, 'now'))
    task = asyncio.create_task(
        admin.post(
            f'/v1/agents/{agent["id"]}/chat/completions',
            headers={'Authorization': 'Bearer ' + key['api_key']},
            json=public_request('time'),
        )
    )
    limited = await drive(app.state.container, task)
    assert limited.status_code == 429 and limited.json()['error']['code'] == 'rate_limit_exceeded'
    assert len(workspace_provider.requests) == 1
    await assert_metering(app, key, application, {'agent_invocation'}, 1)


REPORT_BYTES = b'result=42'


def _paused_sandbox(registered: asyncio.Event, resume: asyncio.Event, *, publish: bool) -> AsyncMock:
    # Closing the sandbox happens after registration, before skill_execution changes to completed.
    content = REPORT_BYTES
    output = SandboxFile(
        'outputs/report.txt', content, hashlib.sha256(content).hexdigest(), 'text/plain', {'valid': True}
    )
    sandbox = AsyncMock()
    sandbox.id = 'disconnect-test'
    sandbox.execute.return_value = SandboxCommandResult(0, 'report created', '')
    sandbox.collect_outputs.return_value = (output,) if publish else ()

    async def pause_before_reply() -> None:
        registered.set()
        await resume.wait()

    sandbox.close.side_effect = pause_before_reply
    return sandbox


async def _disconnect_request(server: uvicorn.Server, request: asyncio.Task[httpx.Response]) -> None:
    # Wait for server-side disconnect cleanup before allowing the worker to finish.
    handlers = tuple(server.server_state.tasks)
    assert handlers and not request.done()
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    await asyncio.gather(*handlers, return_exceptions=True)


@pytest.mark.parametrize('stream', [False, True], ids=['json', 'sse'])
@pytest.mark.parametrize('scenario', ['published', 'no-file', 'explicit-stop'])
async def test_disconnect_during_script_cleanup(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
    scenario: str,
    tcp_server: tuple[uvicorn.Server, str],
) -> None:
    """Disconnect immediately after file registration, before the last model response."""
    model = await workspace_model(admin, workspace_provider, 'assistant-script')
    application, _ = await provision(admin, model)
    await install_package(admin)
    agent = await assistant(admin, model, application_id=application, skill_slugs=[SLUG])
    key = await issue_agent_key(admin, agent, concurrency_limit=1, rpm_limit=1)
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    root = f'/v1/agents/{agent["id"]}'
    body = public_request('生成月报', stream=stream)
    path = root + '/chat/completions'
    lookup = root + '/requests/' + body['client_request_id']
    user = {'user': body['user']}

    registered, resume = asyncio.Event(), asyncio.Event()
    sandbox = _paused_sandbox(registered, resume, publish=scenario != 'no-file')

    def reply(request: dict) -> dict:
        if request['messages'][-1]['role'] == 'tool':
            return {'role': 'assistant', 'content': '月报已生成'}
        return WorkspaceProvider.tool('run_skill_script', {'skill': SLUG, 'script': 'scripts/report.py'}, 'report')

    container = app.state.container
    monkeypatch.setattr(container.assistant_agent.scripts.sandbox, 'create', AsyncMock(return_value=sandbox))
    monkeypatch.setattr(workspace_provider, 'response', reply)
    workspace_provider.requests.clear()
    server, base_url = tcp_server
    async with (
        httpx.AsyncClient(base_url=base_url, timeout=30, trust_env=False) as client,
        asyncio.timeout(30),
        asyncio.TaskGroup() as group,
    ):
        request = group.create_task(client.post(path, headers=headers, json=body))
        group.create_task(drive(container, request))
        await registered.wait()
        try:
            before = (await admin.get(lookup, headers=headers, params=user)).json()
            assert before['status'] == 'running' and not before.get('output_files')
            await _disconnect_request(server, request)
            if scenario == 'explicit-stop':
                stopped = await admin.post(lookup + '/cancel', headers=headers, json=user)
                assert stopped.status_code == 200 and stopped.json()['status'] == 'cancel_requested'
        finally:
            resume.set()

    status = (await admin.get(lookup, headers=headers, params=user)).json()
    assert status['run']['id'] == before['run']['id']
    sandbox.execute.assert_awaited_once()
    if scenario != 'published':
        assert status['status'] == 'cancelled' and not status.get('output_files')
        return
    assert status['status'] == 'completed' and status['skill_execution'] == 'completed'
    (artifact,) = status['output_files']
    replay = await admin.post(path, headers=headers, json=body)
    assert replay.status_code == 200 and artifact['file_id'] in replay.text
    download = await admin.get(lookup + '/files/' + artifact['file_id'] + '/download', headers=headers, params=user)
    assert download.status_code == 200 and download.content == REPORT_BYTES
    assert len(workspace_provider.requests) == 2 and len(await leases_for(app)) == 1
    await assert_metering(app, key, application, {'agent_invocation', 'assistant_skill_model'}, 2)
