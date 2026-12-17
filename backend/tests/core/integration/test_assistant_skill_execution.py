"""Assistant skill execution through console chat and the real sandbox adapter."""

import asyncio
import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from daip.application.work.tools import WorkspaceTools
from daip.infrastructure.sandbox import SandboxCommandResult
from daip.infrastructure.sandbox.adapters.opensandbox import OpenSandboxSession
from daip.runtime.contracts import RunSnapshot
from daip.worker.execution import execute_run
from tests.core.integration.test_assistant_attachments import send, upload
from tests.core.integration.test_assistant_conversations import assistant, conversation
from tests.core.integration.test_work_agent_execution import SANDBOX_VARIABLES, leases_for, turn, workspace_model
from tests.core.integration.test_work_agent_execution import (
    workspace_provider as workspace_provider,  # noqa: PLC0414
)
from tests.core.integration.test_work_agent_execution import (
    workspace_settings as workspace_settings,  # noqa: PLC0414
)
from tests.core.integration.test_workspace_skill_execution import SLUG, install_package
from tests.core.permission_support import account, grants
from tests.core.unit.test_skill_package import archive, markdown
from tests.core.workspace_provider import WorkspaceProvider


@pytest.mark.skipif(not all(os.getenv(key) for key in SANDBOX_VARIABLES), reason='Real OpenSandbox opt-in is required')
@pytest.mark.parametrize(('extension', 'reasoning_only'), [('py', False), ('mjs', False), ('mjs', True)])
async def test_assistant_runs_bound_script_and_returns_owned_artifact(  # noqa: PLR0915 - verify execution, billing and ownership together
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    extension: str,
    reasoning_only: bool,
) -> None:
    script = f'scripts/report.{extension}'
    if extension == 'mjs':
        package_files = [
            (
                script,
                (
                    b"import { load } from './cache.mjs';\n"
                    b"import { readFileSync, writeFileSync } from 'node:fs';\n"
                    b"const input = readFileSync('inputs/attachments/1/source.txt', 'utf8');\n"
                    b"writeFileSync('outputs/report.txt', 'result=' + load(input));\n"
                    b"console.log('report created');\n"
                ),
            ),
            (
                'scripts/cache.mjs',
                (
                    b"import { mkdirSync, writeFileSync } from 'node:fs';\n"
                    b'export function load(value) {\n'
                    b"  const folder = new URL('../data/', import.meta.url);\n"
                    b'  mkdirSync(folder, { recursive: true });\n'
                    b"  writeFileSync(new URL('stations.json', folder), JSON.stringify(value));\n"
                    b'  return value;\n'
                    b'}\n'
                ),
            ),
            ('scripts/stations.mjs', b'console.log("station found: " + process.argv[2]);\n'),
        ]
    else:
        package_files = [
            (
                script,
                (
                    b'from pathlib import Path\n'
                    b'data = Path("inputs/attachments/1/source.txt").read_bytes()\n'
                    b'Path("outputs/report.txt").write_bytes(b"result=" + data)\n'
                    b'print("report created")\n'
                ),
            )
        ]
    await install_package(admin, archive([('SKILL.md', markdown(SLUG, f'Run {script}')), *package_files]))
    model = await workspace_model(admin, workspace_provider, 'assistant-script')
    workspace_provider.requests.clear()
    agent = await assistant(admin, model, skill_slugs=[SLUG])
    chat = await conversation(admin, agent['id'])

    def respond(body: dict[str, object]) -> dict[str, object]:
        outputs = [str(item['content']) for item in body['messages'] if item['role'] == 'tool']
        if extension == 'mjs' and not outputs:
            assert body.get('tools')
            calls = [
                WorkspaceProvider.tool(
                    'run_skill_script',
                    {'skill': SLUG, 'script': 'scripts/stations.mjs', 'args': [city]},
                    f'station-{index}',
                )['tool_calls'][0]
                for index, city in enumerate(('贵阳', '大理'))
            ]
            return {'role': 'assistant', 'content': '', 'tool_calls': calls}
        if not any('report created' in output for output in outputs):
            assert body.get('tools')
            if extension == 'mjs':
                assert len(outputs) == 2 and all('station found:' in output for output in outputs)
            return WorkspaceProvider.tool('run_skill_script', {'skill': SLUG, 'script': script}, 'report')
        if reasoning_only:
            if len(outputs) == 3:
                assert body.get('tools')
                calls = [
                    WorkspaceProvider.tool(
                        'run_skill_script',
                        {'skill': SLUG, 'script': 'scripts/stations.mjs', 'args': [city]},
                        f'followup-{index}',
                    )['tool_calls'][0]
                    for index, city in enumerate(('凯里', '超额调用'))
                ]
                return {'role': 'assistant', 'content': '', 'tool_calls': calls}
            assert {tool['function']['name'] for tool in body.get('tools', [])} == {'get_current_time'}
            assert len(outputs) == 5 and 'station found: 凯里' in outputs[-2] and '"skipped": true' in outputs[-1]
            return {'role': 'assistant', 'content': '', 'reasoning_content': '整理查票结果'}
        return {'role': 'assistant', 'content': '技能脚本已生成报告。'}

    monkeypatch.setattr(workspace_provider, 'response', respond)
    source = await upload(admin, agent['id'], b'42', 'source.txt')
    request_id = str(uuid4())
    accepted = await send(
        admin, agent['id'], chat['id'], [source['id']], message='运行技能脚本生成报告', request_id=request_id
    )
    assert accepted.status_code == 202, accepted.text
    await execute_run(app.state.container, UUID(accepted.json()['id']))
    path = f'/api/agents/{agent["id"]}/conversations/{chat["id"]}'
    response = await admin.get(path)
    assert response.status_code == 200, response.text
    turn = response.json()['turns'][0]['run']
    assert turn['status'] == 'completed', turn
    if reasoning_only:
        assert 'report created' in turn['text'] and '模型未生成最终答复' in turn['text']
        assert '整理查票结果' not in turn['text']
        assert 'station found: 凯里' in turn['text']
        assert '另有 1 项调用未执行' in turn['text']
    else:
        assert turn['text'] == '技能脚本已生成报告。'
    model_calls = (3 if extension == 'mjs' else 2) + int(reasoning_only)
    script_calls = (3 if extension == 'mjs' else 1) + int(reasoning_only)
    assert turn['usage'] == {'input_tokens': 17 * model_calls, 'output_tokens': 3 * model_calls, 'status': 'known'}
    assert len(workspace_provider.requests) == model_calls
    file = turn['result']['output_files'][0]
    download = await admin.get(f'{path}/attachments/{file["file_id"]}/download')
    assert download.status_code == 200 and download.content == b'result=42'
    other = await conversation(admin, agent['id'])
    unrelated = await admin.get(
        f'/api/agents/{agent["id"]}/conversations/{other["id"]}/attachments/{file["file_id"]}/download'
    )
    assert unrelated.status_code == 404
    leases = await leases_for(app)
    assert len(leases) == script_calls and all(lease.task_id is None and lease.status == 'closed' for lease in leases)
    repeated = await send(
        admin, agent['id'], chat['id'], [source['id']], message='运行技能脚本生成报告', request_id=request_id
    )
    assert repeated.status_code == 202 and repeated.json()['id'] == accepted.json()['id']
    await execute_run(app.state.container, UUID(repeated.json()['id']))
    assert len(workspace_provider.requests) == model_calls and len(await leases_for(app)) == script_calls


async def wait_for_assistant_sandbox(app: FastAPI, run_id: UUID) -> RunSnapshot:
    container = app.state.container
    async with asyncio.timeout(30):
        while True:
            async with container.database.sessions() as session:
                snapshot = await container.runs.projection(session, run_id)
            if (snapshot.result or {}).get('skill_execution') == 'waiting_sandbox':
                return snapshot
            assert snapshot.status in {'pending', 'running'}, snapshot
            await asyncio.sleep(0.15)


@pytest.mark.skipif(not all(os.getenv(key) for key in SANDBOX_VARIABLES), reason='Real OpenSandbox opt-in is required')
@pytest.mark.parametrize('cancel', [False, True], ids=['resume', 'cancel-while-waiting'])
async def test_assistant_and_workspace_have_independent_sandbox_slots(  # noqa: PLR0915 - cover wait and cancellation with real sandboxes
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    cancel: bool,
) -> None:
    container = app.state.container
    work = container.work_agent.context
    assert work.policy.sandbox_max_concurrent == container.assistant_agent.scripts.limit == 4
    work.policy = replace(work.policy, sandbox_max_concurrent=1)
    container.assistant_agent.scripts.limit = 1
    await install_package(admin)
    model = await workspace_model(admin, workspace_provider, 'mixed-sandbox')
    agent = await assistant(admin, model, skill_slugs=[SLUG])
    chat = await conversation(admin, agent['id'])
    assistant_holder_chat = await conversation(admin, agent['id'])
    task_response = await admin.post(
        '/api/work/tasks',
        json={'client_request_id': str(uuid4()), 'model_id': model, 'goal': 'WORKSPACE HOLDER'},
    )
    assert task_response.status_code == 201, task_response.text
    task = task_response.json()

    def respond(body: dict[str, object]) -> dict[str, object]:
        messages = body['messages']
        names = {item['function']['name'] for item in body.get('tools', [])}
        if any('WORKSPACE HOLDER' in str(item['content']) for item in messages if item['role'] == 'user'):
            if 'run_python' not in names:
                return WorkspaceProvider.tool('load_tools', {'groups': ['python']}, 'load')
            if not any('work result' in str(item['content']) for item in messages if item['role'] == 'tool'):
                return WorkspaceProvider.tool('run_python', {'code': "print('work result')"}, 'work-1')
            return {'role': 'assistant', 'content': '工作空间已完成。'}
        if 'run_skill_script' in names and not any(item['role'] == 'tool' for item in messages):
            return WorkspaceProvider.tool('run_skill_script', {'skill': SLUG, 'script': 'scripts/report.py'}, 'skill-1')
        assert any(item['role'] == 'tool' and 'report created' in str(item['content']) for item in messages)
        return {'role': 'assistant', 'content': '技能脚本已生成报告。'}

    ready, release = asyncio.Event(), asyncio.Event()
    assistant_ready, assistant_release = asyncio.Event(), asyncio.Event()
    command = WorkspaceTools._command
    execute = OpenSandboxSession.execute

    async def hold_assistant(
        session: OpenSandboxSession,
        code: str,
        *,
        kind: Literal['python', 'shell'] = 'python',
        timeout: int = 45,
        packages: tuple[str, ...] = (),
    ) -> SandboxCommandResult:
        if '/workspace/inputs/skill/scripts/report.py' in code:
            assistant_ready.set()
            await assistant_release.wait()
        return await execute(session, code, kind=kind, timeout=timeout, packages=packages)

    async def hold(tools: WorkspaceTools, arguments: dict[str, object], *, python: bool) -> dict[str, object]:
        await tools._sandbox()
        ready.set()
        await release.wait()
        return await command(tools, arguments, python=python)

    monkeypatch.setattr(WorkspaceTools, '_command', hold)
    monkeypatch.setattr(OpenSandboxSession, 'execute', hold_assistant)
    monkeypatch.setattr(workspace_provider, 'response', respond)
    request = await turn(admin, task, task['goal'], initial=True)
    # A test-specific model executor avoids needing the ARQ worker around the workspace holder.
    work.model_executor = container.run_executor.execute
    holder = asyncio.create_task(container.work_agent.execute(UUID(request['id'])))
    running = [holder]
    try:
        await asyncio.wait_for(ready.wait(), timeout=38)
        first = await send(admin, agent['id'], assistant_holder_chat['id'], [], message='占用小助手沙盒名额')
        assert first.status_code == 202, first.text
        assistant_holder = asyncio.create_task(execute_run(container, UUID(first.json()['id'])))
        running.append(assistant_holder)
        await asyncio.wait_for(assistant_ready.wait(), timeout=38)
        leases = await leases_for(app)
        assert len(leases) == 2 and all(lease.status == 'active' for lease in leases)
        assert {lease.task_id is None for lease in leases} == {True, False}

        accepted = await send(admin, agent['id'], chat['id'], [], message='运行技能脚本')
        assert accepted.status_code == 202, accepted.text
        run_id = UUID(accepted.json()['id'])
        pending = asyncio.create_task(execute_run(container, run_id))
        running.append(pending)
        await wait_for_assistant_sandbox(app, run_id)
        assert len(await leases_for(app)) == 2
        if cancel:
            stopped = await admin.post(f'/api/runs/{run_id}/cancel', json={})
            assert stopped.status_code == 200, stopped.text
            await asyncio.wait_for(pending, timeout=12)
        assistant_release.set()
        await asyncio.gather(assistant_holder, pending)
        assert not holder.done()
        assert any(lease.task_id is not None and lease.status == 'active' for lease in await leases_for(app))
        release.set()
        await holder
        detail = (await admin.get(f'/api/agents/{agent["id"]}/conversations/{chat["id"]}')).json()
        result = detail['turns'][0]['run']
        if cancel:
            assert result['status'] == 'cancelled', result
        else:
            assert result['status'] == 'completed' and result['result']['output_files'], result
        leases = await leases_for(app)
        assert len(leases) == (2 if cancel else 3)
        assert all(item.status == 'closed' for item in leases)
    finally:
        release.set()
        assistant_release.set()
        for running_task in running:
            if not running_task.done():
                running_task.cancel()
        await asyncio.gather(*running, return_exceptions=True)


@pytest.mark.parametrize('preview', [False, True], ids=['conversation', 'preview'])
async def test_assistant_clock_runs_without_skills_or_sandbox(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    preview: bool,
) -> None:
    model = await workspace_model(admin, workspace_provider, 'assistant-clock')
    workspace_provider.requests.clear()
    monkeypatch.setattr(
        'daip.application.agents.tool_provider.utcnow', lambda: datetime(2026, 12, 16, 17, 2, 3, tzinfo=UTC)
    )

    def respond(body: dict) -> dict[str, object]:
        tools = {tool['function']['name'] for tool in body.get('tools', [])}
        outputs = [message for message in body['messages'] if message['role'] == 'tool']
        if not outputs:
            assert tools == {'get_current_time'}
            return WorkspaceProvider.tool('get_current_time', {}, 'clock')
        assert not tools and outputs[-1]['tool_call_id'] == 'clock'
        assert json.loads(outputs[-1]['content']) == {
            'current_datetime': '2026-12-17T01:02:03+08:00',
            'timezone': 'Asia/Shanghai',
        }
        return {'role': 'assistant', 'content': '现在是北京时间 01:02:03。'}

    monkeypatch.setattr(workspace_provider, 'response', respond)
    permissions = grants('platform:agents', 'use', 'create', 'publish', 'debug')
    async with account(admin, app, *permissions) as (member, _, _):
        agent = await assistant(member, model)
        root = f'/api/agents/{agent["id"]}'
        if preview:
            response = await member.post(
                root + '/preview',
                json={
                    'client_request_id': str(uuid4()),
                    'messages': [{'role': 'user', 'content': '现在几点？'}],
                },
            )
        else:
            chat = await conversation(member, agent['id'])
            response = await send(member, agent['id'], chat['id'], [], message='现在几点？')
        assert response.status_code == 202, response.text
        identifier = response.json()['id']
        await execute_run(app.state.container, UUID(identifier))
        result = (await member.get(f'/api/runs/{identifier}')).json()
        assert result['status'] == 'completed', result
        assert result['text'] == '现在是北京时间 01:02:03。'
        assert result['usage'] == {'input_tokens': 34, 'output_tokens': 6, 'status': 'known'}
        assert len(workspace_provider.requests) == 2
        assert await leases_for(app) == []


async def test_assistant_requires_script_permission(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = await workspace_model(admin, workspace_provider, 'assistant-text-only')
    permissions = grants('platform:agents', 'use', 'create', 'publish') | grants('platform:skills', 'use', 'create')
    async with account(admin, app, *permissions) as (member, _, _):
        await install_package(member)
        agent = await assistant(member, model, skill_slugs=[SLUG])
        chat = await conversation(member, agent['id'])

        def respond(body: dict[str, object]) -> dict[str, object]:
            assert {tool['function']['name'] for tool in body.get('tools', [])} == {'get_current_time'}
            return {'role': 'assistant', 'content': '可以按技能说明回答。'}

        monkeypatch.setattr(workspace_provider, 'response', respond)
        accepted = await send(member, agent['id'], chat['id'], [], message='运行技能脚本')
        assert accepted.status_code == 202, accepted.text
        await execute_run(app.state.container, UUID(accepted.json()['id']))
        detail = (await member.get(f'/api/agents/{agent["id"]}/conversations/{chat["id"]}')).json()
        assert detail['turns'][0]['run']['status'] == 'completed', detail
        assert await leases_for(app) == []


@pytest.mark.skipif(not all(os.getenv(key) for key in SANDBOX_VARIABLES), reason='Real OpenSandbox opt-in is required')
async def test_cancel_running_assistant_script_reclaims_real_sandbox(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    await install_package(
        admin,
        archive(
            [
                ('SKILL.md', markdown(SLUG, 'Run scripts/report.py')),
                ('scripts/report.py', b'import time\ntime.sleep(35)\n'),
            ]
        ),
    )
    model = await workspace_model(admin, workspace_provider, 'assistant-script-cancel')
    agent = await assistant(admin, model, skill_slugs=[SLUG])
    chat = await conversation(admin, agent['id'])
    entered = asyncio.Event()
    original = OpenSandboxSession.execute

    async def execute(
        session: OpenSandboxSession,
        code: str,
        *,
        kind: Literal['python', 'shell'] = 'python',
        timeout: int = 45,
        packages: tuple[str, ...] = (),
    ) -> SandboxCommandResult:
        entered.set()
        return await original(session, code, kind=kind, timeout=timeout, packages=packages)

    monkeypatch.setattr(OpenSandboxSession, 'execute', execute)
    monkeypatch.setattr(
        workspace_provider,
        'response',
        lambda _: WorkspaceProvider.tool('run_skill_script', {'skill': SLUG, 'script': 'scripts/report.py'}, 'skill-1'),
    )
    accepted = await send(admin, agent['id'], chat['id'], [], message='运行技能脚本')
    assert accepted.status_code == 202, accepted.text
    run_id = UUID(accepted.json()['id'])
    running = asyncio.create_task(execute_run(app.state.container, run_id))
    try:
        await asyncio.wait_for(entered.wait(), timeout=30)
        [lease] = await leases_for(app)
        assert lease.status == 'active' and lease.sandbox_id
        stopped = await admin.post(f'/api/runs/{run_id}/cancel', json={})
        assert stopped.status_code == 200, stopped.text
        await asyncio.wait_for(running, timeout=20)
        [closed] = await leases_for(app)
        assert closed.status == 'closed' and closed.sandbox_id == lease.sandbox_id
        detail = (await admin.get(f'/api/agents/{agent["id"]}/conversations/{chat["id"]}')).json()
        assert detail['turns'][0]['run']['status'] == 'cancelled'
    finally:
        if not running.done():
            running.cancel()
        await asyncio.gather(running, return_exceptions=True)
