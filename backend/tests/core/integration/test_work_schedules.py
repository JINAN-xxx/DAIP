"""Workspace schedules share the task queue and preserve owned execution history."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import update

from daip.application.work.schedules import next_occurrence
from daip.modules.work.orm import WorkSchedule
from daip.modules.work.public import WorkScheduleConfig
from daip.shared.time import utcnow
from tests.core.integration.test_work_agent_execution import consume, workspace_model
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


async def test_due_schedules_deduplicate_and_wait_for_the_owners_existing_run(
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
    manual = await admin.post(f'{path}/runs', json=occurrence)
    assert manual.status_code == 202, manual.text
    assert (await admin.post(f'{path}/runs', json=occurrence)).json()['run_id'] == manual.json()['run_id']

    schedules = app.state.container.work_schedules
    await asyncio.gather(schedules.tick(), schedules.tick())
    waiting = (await admin.get(BASE)).json()[0]
    assert waiting['waiting_for_capacity'] is True
    assert len((await admin.get(f'{path}/runs')).json()) == 1
    await consume(app)
    await due(app, row['id'])
    await asyncio.gather(schedules.tick(), schedules.tick())
    history = (await admin.get(f'{path}/runs')).json()
    assert len(history) == 2 and history[0]['scheduled_for']
    assert history[0]['run_id'] != manual.json()['run_id']
    await consume(app)
    await schedules.tick()
    history = (await admin.get(f'{path}/runs')).json()
    assert len(history) == 2 and all(item['status'] == 'completed' for item in history)
    result = (await admin.get(f'/api/work/tasks/{history[0]["task_id"]}')).json()
    assert len([item for item in result['messages'] if item['role'] == 'user']) == 1
    assert any(item['role'] == 'assistant' and item['content'] for item in result['messages'])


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
