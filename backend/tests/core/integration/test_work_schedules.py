"""Workspace schedules share the task queue and preserve owned execution history."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update

from daip.application.work.schedules import next_occurrence
from daip.modules.work.orm import WorkSchedule
from daip.modules.work.public import WorkScheduleConfig
from daip.shared.time import utcnow
from tests.core.integration.test_work_agent_execution import consume, turn, workspace_model
from tests.core.integration.test_work_agent_execution import workspace_provider as workspace_provider  # noqa: PLC0414
from tests.core.permission_support import account, grants
from tests.core.workspace_provider import WorkspaceProvider

BASE = '/api/work/schedules'


def configuration(model_id: str) -> dict[str, object]:
    return {'title': '每日简报', 'goal': '请生成业务简报', 'model_id': model_id, 'time': '09:00', 'weekday': None}


def test_daily_and_weekly_schedules_use_beijing_time() -> None:
    config = WorkScheduleConfig.model_validate(configuration(str(uuid4())))
    now = datetime(2026, 12, 21, 1, tzinfo=UTC)
    assert next_occurrence(config, now - timedelta(seconds=1)) == now
    assert next_occurrence(config, now) == now + timedelta(days=1)
    assert next_occurrence(config.model_copy(update={'weekday': 0}), now) == now + timedelta(days=7)


async def due(app: FastAPI, schedule_id: str) -> None:
    now = utcnow() - timedelta(seconds=1)
    async with app.state.container.database.sessions.begin() as session:
        await session.execute(
            update(WorkSchedule).where(WorkSchedule.id == UUID(schedule_id)).values(next_run_at=now, available_at=now)
        )


async def test_manual_and_scheduled_tasks_queue_independently(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider
) -> None:
    model = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    config = configuration(model)
    create = {**config, 'client_request_id': str(uuid4())}
    response = await admin.post(BASE, json=create)
    assert response.status_code == 201, response.text
    row = response.json()
    assert (await admin.post(BASE, json=create)).json()['id'] == row['id']
    path = f'{BASE}/{row["id"]}'
    await due(app, row['id'])

    occurrence = {'client_request_id': str(uuid4())}
    immediate = await admin.post(f'{path}/runs', json=occurrence)
    assert immediate.status_code == 202, immediate.text
    immediate_run = immediate.json()
    assert (await admin.post(f'{path}/runs', json=occurrence)).json()['run_id'] == immediate_run['run_id']

    goal = '你好'
    created = await admin.post(
        '/api/work/tasks', json={'client_request_id': str(uuid4()), 'model_id': model, 'goal': goal}
    )
    assert created.status_code == 201, created.text
    task = created.json()
    manual = await turn(admin, task, goal, initial=True)

    schedules = app.state.container.work_schedules
    await asyncio.gather(schedules.tick(), schedules.tick())
    history = (await admin.get(f'{path}/runs')).json()
    assert len(history) == 2
    scheduled, first = history
    assert scheduled['scheduled_for'] and first['run_id'] == immediate_run['run_id']
    assert len({manual['resource_id'], scheduled['task_id'], first['task_id']}) == 3
    assert all(item['status'] == 'pending' for item in history)

    stopped = await admin.post(f'/api/work/tasks/{first["task_id"]}/runs/{first["run_id"]}/cancel', json={})
    assert stopped.status_code == 200 and stopped.json()['status'] == 'cancelled', stopped.text
    pending = await admin.get(f'/api/work/tasks/{task["id"]}/runs/{manual["id"]}')
    assert pending.json()['status'] == 'pending'
    statuses = {item['run_id']: item['status'] for item in (await admin.get(f'{path}/runs')).json()}
    assert statuses == {first['run_id']: 'cancelled', scheduled['run_id']: 'pending'}

    await consume(app)
    await schedules.tick()
    history = (await admin.get(f'{path}/runs')).json()
    assert [item['status'] for item in history] == ['completed', 'cancelled']
    result = (await admin.get(f'/api/work/tasks/{scheduled["task_id"]}')).json()
    assert [item['role'] for item in result['messages']] == ['user', 'assistant']
    assert result['messages'][-1]['content']
    result = (await admin.get(f'/api/work/tasks/{task["id"]}/runs/{manual["id"]}')).json()
    assert result['status'] == 'completed'
    scheduled_requests = [
        request
        for request in workspace_provider.requests
        if any(message['role'] == 'user' and config['goal'] in message['content'] for message in request['messages'])
    ]
    assert scheduled_requests and all(
        item['function']['name'] != 'draft_work_schedule'
        for request in scheduled_requests
        for item in request.get('tools', [])
    )


async def test_overlapping_requests_on_one_task_only_admit_one_turn(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider
) -> None:
    model = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    created = await admin.post('/api/work/tasks', json={'client_request_id': str(uuid4()), 'model_id': model})
    assert created.status_code == 201, created.text
    task = created.json()
    path = f'/api/work/tasks/{task["id"]}/runs'
    bodies = [
        {'client_request_id': str(uuid4()), 'expected_version': task['version'], 'message': message}
        for message in ('你好', '另一个请求')
    ]
    first, second = await asyncio.gather(*(admin.post(path, json=body) for body in bodies))
    assert sorted((first.status_code, second.status_code)) == [202, 409]
    accepted_index = 0 if first.status_code == 202 else 1
    accepted = (first, second)[accepted_index].json()
    replay = await admin.post(path, json=bodies[accepted_index])
    assert replay.status_code == 202 and replay.json()['id'] == accepted['id']
    await consume(app)
    result = (await admin.get(f'/api/work/tasks/{task["id"]}')).json()
    assert [item['role'] for item in result['messages']] == ['user', 'assistant']
    assert result['messages'][0]['content'] == bodies[accepted_index]['message']


async def test_schedule_crud_and_history_are_private(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider
) -> None:
    model = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    config = configuration(model)
    permissions = grants('platform:work', 'create', 'use', 'update', 'delete')
    async with account(admin, app, *permissions) as (member, _, _):
        result = await member.post(BASE, json={**config, 'client_request_id': str(uuid4())})
        assert result.status_code == 201, result.text
        row = result.json()
        path = f'{BASE}/{row["id"]}'
        assert (await admin.get(BASE)).json() == []
        assert (await admin.get(f'{path}/runs')).status_code == 404
        assert (await admin.post(f'{path}/runs', json={'client_request_id': str(uuid4())})).status_code == 404
        await due(app, row['id'])
        paused = await member.patch(path, json={**config, 'expected_version': row['version'], 'enabled': False})
        assert paused.status_code == 200, paused.text
        assert paused.json()['next_run_at'] is None
        await app.state.container.work_schedules.tick()
        assert (await member.get(f'{path}/runs')).json() == []
        stale = await member.patch(path, json={**config, 'expected_version': row['version'], 'enabled': True})
        assert stale.status_code == 409
        enabled = await member.patch(
            path, json={**config, 'expected_version': paused.json()['version'], 'enabled': True, 'weekday': 0}
        )
        assert enabled.status_code == 200 and enabled.json()['next_run_at']
        removed = await member.delete(path, params={'expected_version': enabled.json()['version']})
        assert removed.status_code == 204
        assert (await member.get(BASE)).json() == []


async def test_workspace_conversation_prepares_schedule_for_the_existing_form(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id = await workspace_model(admin, workspace_provider, 'workspace-schedule-draft')
    goal = '每周五下午五点整理一份销售周报'

    def reply(body: dict[str, object]) -> dict[str, object]:
        outputs = [item for item in body['messages'] if item['role'] == 'tool']
        if not outputs:
            assert any(item['function']['name'] == 'draft_work_schedule' for item in body['tools'])
            return WorkspaceProvider.tool(
                'draft_work_schedule',
                {'title': '销售周报', 'goal': '整理一份销售周报', 'time': '17:00', 'weekday': 4},
                'schedule-draft',
            )
        assert json.loads(outputs[0]['content'])['data']['schedule_draft']['model_id'] == model_id
        return {'role': 'assistant', 'content': '已生成计划，请打开计划保存。'}

    monkeypatch.setattr(workspace_provider, 'response', reply)
    response = await admin.post(
        '/api/work/tasks', json={'client_request_id': str(uuid4()), 'model_id': model_id, 'goal': goal}
    )
    assert response.status_code == 201, response.text
    task = response.json()
    await turn(admin, task, goal, initial=True)
    await consume(app)
    detail = (await admin.get(f'/api/work/tasks/{task["id"]}')).json()
    (step,) = [item for item in detail['steps'] if item['name'] == 'draft_work_schedule']
    assert step['status'] == 'succeeded' and step['result']['success']
    draft = step['result']['data']['schedule_draft']
    assert draft == {
        'model_id': model_id,
        'title': '销售周报',
        'goal': '整理一份销售周报',
        'time': '17:00',
        'weekday': 4,
        'skill_slugs': [],
    }
    assert (await admin.get(BASE)).json() == []
    body = {**draft, 'client_request_id': step['id']}
    saved = await admin.post(BASE, json=body)
    assert saved.status_code == 201 and saved.json()['configuration'] == draft
    assert (await admin.post(BASE, json=body)).json()['id'] == saved.json()['id']
