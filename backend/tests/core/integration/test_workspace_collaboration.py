"""Workspace skill context, independent reads, and delivery on the last model call."""

import asyncio
import hashlib
import json
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from daip.infrastructure.sandbox import SandboxFile
from daip.modules.files.public import FileInfo
from daip.shared.principal import Principal
from tests.core.integration.test_work_agent_execution import consume, leases_for, turn, workspace_model
from tests.core.integration.test_work_agent_execution import workspace_provider as workspace_provider  # noqa: PLC0414
from tests.core.integration.test_work_agent_resume import continue_task
from tests.core.integration.test_workspace_skill_execution import SLUG, install_package
from tests.core.permission_support import account, grants
from tests.core.workspace_provider import WorkspaceProvider


async def create_task(admin: httpx.AsyncClient, model: str, **config: object) -> dict:
    created = await admin.post(
        '/api/work/tasks',
        json={
            'client_request_id': str(uuid4()),
            'model_id': model,
            **config,
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


async def test_skill_and_tools_load_in_one_round_with_one_copy_of_instructions(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await install_package(admin)
    model = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    task = await create_task(admin, model, skill_slugs=[SLUG])
    workspace_provider.requests.clear()

    def respond(body: dict) -> dict:
        if not any(m['role'] == 'tool' for m in body['messages']):
            return WorkspaceProvider.tool('load_skill', {'name': SLUG, 'groups': ['shell']}, 'prepare')
        names = {item['function']['name'] for item in body['tools']}
        assert 'execute' in names and 'run_python' not in names
        assert (
            sum(item['content'].count('Run scripts/report.py using assets/value.txt.') for item in body['messages'])
            == 1
        )
        data = json.loads(body['messages'][-1]['content'])['data']
        assert 'instructions' not in data and data['loaded_toolsets'] == ['shell']
        assert data['workspace_path'] == 'inputs/skills/' + SLUG
        return {'role': 'assistant', 'content': '已准备好命令行工具和技能。'}

    monkeypatch.setattr(workspace_provider, 'response', respond)
    run = await turn(admin, task, '同时准备报表技能和命令行工具')
    await consume(app)
    final = (await admin.get(f'/api/work/tasks/{task["id"]}/runs/{run["id"]}')).json()
    assert final['status'] == 'completed', final
    assert len(workspace_provider.requests) == 2
    assert await leases_for(app) == []


@pytest.mark.parametrize('tool', ['read_document', 'read_sheet'])
async def test_independent_reads_overlap_and_preserve_each_source(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
) -> None:
    model = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    task = await create_task(admin, model)
    path = f'/api/work/tasks/{task["id"]}'
    for index in (1, 2):
        content = f'days,{index * 30}'
        if tool == 'read_sheet':
            # Larger than the generic 10k-character tool preview, within the reader's byte cap.
            content = '\n'.join(f'{n},{index * 30},' + ('x' * 95 + ',') * 4 + 'END' for n in range(1, 41))
        uploaded = await admin.post(
            path + f'/files?filename=contract{index}.csv',
            content=content.encode(),
            headers={'Content-Type': 'application/octet-stream'},
        )
        assert uploaded.status_code == 201, uploaded.text
        task = uploaded.json()
    ids = [item['file_id'] for item in task['inputs']]
    context = app.state.container.work_agent.context
    workspace_provider.requests.clear()
    original = context.queries.read
    entered: set[str] = set()
    both = asyncio.Event()

    async def read(principal: Principal, file_id: UUID) -> tuple[FileInfo, bytes]:
        entered.add(str(file_id))
        if len(entered) == len(ids):
            both.set()
        await asyncio.wait_for(both.wait(), 4)
        return await original(principal, file_id)

    def respond(body: dict) -> dict:
        messages = [m for m in body['messages'] if m['role'] == 'tool']
        if not messages:
            calls = [
                WorkspaceProvider.tool(tool, {'file_id': identifier}, identifier)['tool_calls'][0] for identifier in ids
            ]
            return {'role': 'assistant', 'content': '', 'tool_calls': calls}
        values = []
        for message in messages:
            result = json.loads(message['content'])
            assert result['source'] == ['file:' + message['tool_call_id']]
            data = result['data']
            assert data['file_id'] == message['tool_call_id']
            if tool == 'read_sheet':
                assert data['next_row'] is None and 'preview' not in data
                assert [int(row[0]) for row in data['rows']] == list(range(1, 41))
                assert all(row[-1] == 'END' for row in data['rows'])
            values.append(
                int(data['items'][0]['text'].split(',')[-1] if tool == 'read_document' else data['rows'][0][1])
            )
        return {'role': 'assistant', 'content': f'相差 {max(values) - min(values)} 天'}

    monkeypatch.setattr(context.queries, 'read', read)
    monkeypatch.setattr(workspace_provider, 'response', respond)
    run = await turn(admin, task, '对比两份合同的期限')
    await consume(app)
    final = (await admin.get(path + '/runs/' + run['id'])).json()
    assert final['status'] == 'completed' and final['text'] == '相差 30 天', final
    assert entered == set(ids)
    assert len(workspace_provider.requests) == 2
    steps = [s for s in (await admin.get(path)).json()['steps'] if s['name'] == tool]
    assert len(steps) == 2 and all(s['status'] == 'succeeded' for s in steps)
    assert max(s['created_at'] for s in steps) < min(s['updated_at'] for s in steps)


async def test_last_model_call_gets_live_budget_and_saved_output_before_final_text(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    task = await create_task(admin, model, approval_mode='auto')
    path = f'/api/work/tasks/{task["id"]}'
    context = app.state.container.work_agent.context
    monkeypatch.setattr(context, 'policy', replace(context.policy, model_calls=4, tool_calls=5))
    content = b'total,42'
    output = SandboxFile(
        'outputs/summary.csv', content, hashlib.sha256(content).hexdigest(), 'text/csv', {'valid': True}
    )
    sandbox = AsyncMock()
    sandbox.id = 'test-budget'
    sandbox.snapshot_files.return_value = (output,)
    sandbox.collect_outputs.return_value = (output,)
    adapter = AsyncMock()
    adapter.check.return_value = True
    adapter.create.return_value = sandbox
    monkeypatch.setattr(context, 'sandbox', adapter)
    workspace_provider.requests.clear()

    def respond(body: dict) -> dict:
        count = len([m for m in body['messages'] if m['role'] == 'tool'])
        system = body['messages'][0]['content']
        assert f'模型 {4 - count} 次' in system and f'工具 {5 - count} 次' in system
        assert '本轮剩余预算' in system and ' 秒' in system
        if count == 0:
            return WorkspaceProvider.tool(
                'write_todos',
                {
                    'todos': [
                        {'content': '保存已核对的汇总表', 'status': 'in_progress'},
                        {'content': '制作图表', 'status': 'pending'},
                    ]
                },
                'plan',
            )
        if count == 1:
            return WorkspaceProvider.tool('load_tools', {'groups': ['files']}, 'files')
        if count == 2:
            return WorkspaceProvider.tool('write_file', {'path': output.path, 'content': content.decode()}, 'save')
        assert not body.get('tools') and '已登记的成果文件' in system and 'summary.csv' in system
        return {'role': 'assistant', 'content': '汇总表已保存，图表尚未制作。'}

    monkeypatch.setattr(workspace_provider, 'response', respond)
    run = await turn(admin, task, '汇总后画图')
    await consume(app)
    final = (await admin.get(path + '/runs/' + run['id'])).json()
    assert final['status'] == 'completed' and '图表尚未制作' in final['text'], final
    assert len(workspace_provider.requests) == 4
    detail = (await admin.get(path)).json()
    assert detail['execution_state'] == 'paused'
    assert detail['steps'][-1]['result']['closing_reason'] == 'model'
    [file] = detail['artifacts']
    assert (await admin.get(path + '/artifacts/' + file['id'] + '/download')).content == content
    sandbox.collect_outputs.assert_awaited_once()


@pytest.mark.parametrize('mode', ['model', 'tool', 'done', 'read_batch', 'mixed_batch'])
async def test_closing_without_a_plan_and_batch_admission(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    model = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    task = await create_task(admin, model)
    path = '/api/work/tasks/' + task['id']
    context = app.state.container.work_agent.context
    policy = replace(
        context.policy, model_calls=2 if mode in {'model', 'done'} else 5, tool_calls=1 if mode != 'model' else 5
    )
    monkeypatch.setattr(context, 'policy', policy)
    workspace_provider.requests.clear()

    def respond(body: dict) -> dict:
        if body.get('tools'):
            clock = WorkspaceProvider.tool('get_current_time', {}, 'time-1')
            if mode.endswith('_batch'):
                extra = (
                    WorkspaceProvider.tool('list_inputs', {}, 'list-1')
                    if mode == 'read_batch'
                    else WorkspaceProvider.tool(
                        'write_todos', {'todos': [{'content': '更新', 'status': 'pending'}]}, 'write-1'
                    )
                )
                clock['tool_calls'].extend(extra['tool_calls'])
            return clock
        if mode == 'done':
            return {'role': 'assistant', 'content': '已完成\n时间查询结果。'}
        if mode.endswith('_batch'):
            # Even an incorrect model completion signal cannot hide skipped operations.
            return {'role': 'assistant', 'content': '已完成\n仍有操作未执行。'}
        return {'role': 'assistant', 'content': '尚未核对台账。'}

    monkeypatch.setattr(workspace_provider, 'response', respond)
    run = await turn(admin, task, '查询当前时间' if mode == 'done' else '查时间并核对台账')
    await consume(app)
    final = (await admin.get(path + '/runs/' + run['id'])).json()
    detail = (await admin.get(path)).json()
    assert final['status'] == 'completed' and final['text'], final
    assert detail['execution_state'] == ('completed' if mode == 'done' else 'paused')
    assert len(workspace_provider.requests) == 2
    assert not workspace_provider.requests[-1].get('tools')
    assert not detail['plan']
    executed = [step['name'] for step in detail['steps'] if step['kind'] == 'tool']
    assert executed == ([] if mode == 'mixed_batch' else ['get_current_time'])
    if mode == 'done':
        assert final['text'] == '时间查询结果。'
    if mode.endswith('_batch'):
        assert detail['steps'][-1]['result']['closing_reason'] == 'batch'
        results = [m for m in workspace_provider.requests[-1]['messages'] if m['role'] == 'tool']
        assert len(results) == 2
        assert '未执行' in results[-1]['content']

    if mode == 'model':
        monkeypatch.setattr(workspace_provider, 'response', lambda _: {'role': 'assistant', 'content': '已继续核对。'})
        await continue_task(admin, task['id'])
        await consume(app)
        resumed = (await admin.get(path)).json()
        assert resumed['execution_state'] == 'completed'
        assert len([m for m in resumed['messages'] if m['role'] == 'user']) == 1
        assert len([s for s in resumed['steps'] if s['name'] == 'get_current_time']) == 1


@pytest.mark.parametrize('after_tool', [False, True], ids=['zero-balance', 'insufficient-mid-turn'])
async def test_member_can_resume_after_credits_are_granted(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    after_tool: bool,
) -> None:
    model = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    price = await admin.post(
        f'/api/billing/models/{model}/rates',
        json={'billing_mode': 'token', 'output_points': '1', 'client_request_id': uuid4().hex},
    )
    assert price.status_code == 201, price.text

    def respond(body: dict) -> dict:
        if after_tool and not any(m['role'] == 'tool' for m in body['messages']):
            return WorkspaceProvider.tool('get_current_time', {}, 'check-time')
        return {'role': 'assistant', 'content': '任务已完成'}

    monkeypatch.setattr(workspace_provider, 'response', respond)
    workspace_provider.requests.clear()
    async with account(admin, app, *grants('platform:work', 'create', 'use', 'update')) as (client, _, user):

        async def grant(points: str) -> None:
            response = await admin.post(
                f'/api/billing/accounts/{user["id"]}/adjust',
                json={'kind': 'grant', 'points': points, 'reason': '任务续跑测试', 'client_request_id': uuid4().hex},
            )
            assert response.status_code == 200, response.text

        if after_tool:
            # Only enough for the first reservation of 4096 output tokens.
            await grant('0.004096')
        task = await create_task(client, model)
        path = '/api/work/tasks/' + task['id']
        run = await turn(client, task, '核对当前时间')
        await consume(app)
        stopped = (await client.get(path + '/runs/' + run['id'])).json()
        assert stopped['error']['code'] == 'credits_insufficient', stopped
        assert stopped['status'] == 'interrupted'
        assert (await client.get(path)).json()['execution_state'] == 'paused'
        assert len(workspace_provider.requests) == int(after_tool)
        balance = (await client.get('/api/billing/me')).json()
        assert Decimal(balance['reserved_points']) == 0
        assert Decimal(balance['used_points']) == (Decimal('0.000003') if after_tool else 0)

        await grant('1')
        await continue_task(client, task['id'])
        await consume(app)
        detail = (await client.get(path)).json()
        assert detail['execution_state'] == 'completed', detail['execution_state']
        assert detail['messages'][-1]['content'] == '任务已完成'
        assert [m['content'] for m in detail['messages'] if m['role'] == 'user'] == ['核对当前时间']
        assert len([s for s in detail['steps'] if s['name'] == 'get_current_time']) == int(after_tool)
        assert len(workspace_provider.requests) == 1 + int(after_tool)
        balance = (await client.get('/api/billing/me')).json()
        assert Decimal(balance['reserved_points']) == 0
        assert Decimal(balance['used_points']) == Decimal('0.000003') * len(workspace_provider.requests)
