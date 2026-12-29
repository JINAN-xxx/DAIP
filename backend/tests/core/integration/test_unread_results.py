from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI

from daip.worker.execution import execute_run
from tests.core.integration.test_chat_runs import admit
from tests.core.integration.test_work_agent_execution import consume, turn, workspace_model
from tests.core.integration.test_work_agent_execution import workspace_provider as workspace_provider  # noqa: PLC0414
from tests.core.permission_support import account, grants
from tests.core.workspace_provider import WorkspaceProvider


async def test_viewed_results_are_cleared_individually_and_scoped_to_the_owner(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str, workspace_provider: WorkspaceProvider
) -> None:
    workspace_model_id = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    conversation_id, chat = await admit(admin, model_id)
    created = await admin.post(
        '/api/work/tasks', json={'goal': '你好', 'model_id': workspace_model_id, 'client_request_id': str(uuid4())}
    )
    assert created.status_code == 201, created.text
    task = created.json()
    work = await turn(admin, task, '你好', initial=True)

    unread = '/api/runs/unread'
    assert (await admin.get(unread)).json() == {'chat': [], 'work': []}
    await execute_run(app.state.container, UUID(chat['id']))
    await consume(app)

    chat_result = {'resource_id': conversation_id, 'run_id': chat['id']}
    work_result = {'resource_id': task['id'], 'run_id': work['id']}
    assert (await admin.get(unread)).json() == {'chat': [chat_result], 'work': [work_result]}

    async with account(admin, app, *grants('platform:chat', 'use'), *grants('platform:work', 'use')) as (member, _, _):
        assert (await member.get(unread)).json() == {'chat': [], 'work': []}
        assert (await member.post(f'{unread}/read', json={'run_ids': [chat['id'], work['id']]})).status_code == 204

    assert (await admin.get(unread)).json() == {'chat': [chat_result], 'work': [work_result]}
    for _ in range(2):
        assert (await admin.post(f'{unread}/read', json={'run_ids': [chat['id']]})).status_code == 204
    assert (await admin.get(unread)).json() == {'chat': [], 'work': [work_result]}

    current_task = (await admin.get(f'/api/work/tasks/{task["id"]}')).json()
    removed = await admin.request(
        'DELETE', f'/api/work/tasks/{task["id"]}', params={'expected_version': current_task['version']}, json={}
    )
    assert removed.status_code == 204, removed.text
    assert (await admin.get(unread)).json() == {'chat': [], 'work': []}
