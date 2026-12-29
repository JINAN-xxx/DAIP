"""Public task requests through ARQ, metered native Runs and real PostgreSQL Agent checkpoints."""

import asyncio
import io
import json
import os
import threading
import zipfile
from collections.abc import Iterator
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select, text

from daip.application.work.tools import WorkspaceTools
from daip.bootstrap.settings import Settings
from daip.modules.work.orm import WorkSandboxLease
from daip.runtime.orm import Run
from daip.worker.main import build_worker
from tests.core.billing_support import enable_free_billing
from tests.core.integration.test_platform_module_permissions import grant, member
from tests.core.permission_support import grants
from tests.core.workspace_provider import WorkspaceProvider

SANDBOX_VARIABLES = ('ZHIHENG_TEST_SANDBOX_URL', 'ZHIHENG_TEST_SANDBOX_API_KEY', 'ZHIHENG_TEST_SANDBOX_IMAGE')


@pytest.fixture(autouse=True)
def workspace_settings(settings: Settings) -> None:
    if all(os.getenv(key) for key in SANDBOX_VARIABLES):
        settings.sandbox_url = os.environ['ZHIHENG_TEST_SANDBOX_URL']
        settings.sandbox_api_key = SecretStr(os.environ['ZHIHENG_TEST_SANDBOX_API_KEY'])
        settings.sandbox_image = os.environ['ZHIHENG_TEST_SANDBOX_IMAGE']
    settings.sandbox_run_seconds = 120
    if os.getenv('DAIP_TEST_SANDBOX_QUEUE') == '1':
        settings.sandbox_max_concurrent = 4
        settings.worker_workspace_slots = 8
        settings.sandbox_run_seconds = 240
        settings.provider_timeout_seconds = 15
    if os.getenv('ZHIHENG_TEST_LIVE_MODEL_CONFIG'):
        settings.provider_timeout_seconds = 120
        settings.lease_seconds = 30
        settings.sandbox_run_seconds = 240


@pytest.fixture
def workspace_provider() -> Iterator[WorkspaceProvider]:
    server = WorkspaceProvider()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


async def workspace_model(
    admin: httpx.AsyncClient, provider: WorkspaceProvider, upstream: str, *, window: int | None = None
) -> str:
    connection = await admin.post(
        '/api/models/connections',
        json={
            'name': upstream,
            'base_url': f'http://127.0.0.1:{provider.server_port}/v1',
            'api_key': 'test-only',
        },
    )
    assert connection.status_code == 201, connection.text
    model = await admin.post(
        '/api/models',
        json={
            'name': upstream,
            'connection_id': connection.json()['id'],
            'upstream_model': upstream,
            'max_output_tokens': 4096,
            'context_window_tokens': window,
        },
    )
    assert model.status_code == 201, model.text
    await enable_free_billing(admin)
    return model.json()['id']


async def consume(app: FastAPI, *, seconds: int = 30) -> None:
    worker = build_worker(app.state.container, burst=True)
    try:
        await asyncio.wait_for(worker.async_run(), timeout=seconds)
    finally:
        await worker.close()


async def turn(
    admin: httpx.AsyncClient, task: dict[str, object], message: str, *, initial: bool = False
) -> dict[str, object]:
    response = await admin.post(
        f'/api/work/tasks/{task["id"]}/runs',
        json={
            'client_request_id': task['create_client_request_id'] if initial else str(uuid4()),
            'expected_version': task['version'],
            'message': message,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


async def approve_pending_sandbox_operation(
    client: httpx.AsyncClient, task_id: str, tool_name: str
) -> dict[str, object]:
    path = f'/api/work/tasks/{task_id}'
    async with asyncio.timeout(40):
        while True:
            response = await client.get(path)
            assert response.status_code == 200, response.text
            task = response.json()
            if task['execution_state'] == 'waiting_approval':
                break
            assert task['current_run_id'], task
            await asyncio.sleep(0.2)
    step = next(item for item in task['steps'] if item['kind'] == 'approval' and item['status'] == 'pending')
    actions = step['details']['actions']
    assert {item['name'] for item in actions.values()} == {tool_name}
    response = await client.post(
        path + '/runs',
        json={
            'client_request_id': str(uuid4()),
            'expected_version': task['version'],
            'resume': True,
            'approval': {'step_id': step['id'], 'decisions': dict.fromkeys(actions, 'approve')},
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


async def test_greeting_uses_real_agent_checkpoints_and_metered_children_without_sandbox(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
) -> None:
    model_id = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    created = await admin.post(
        '/api/work/tasks',
        json={
            'client_request_id': str(uuid4()),
            'model_id': model_id,
            'goal': '你好',
        },
    )
    assert created.status_code == 201, created.text
    task = created.json()
    run = await turn(admin, task, '你好', initial=True)
    await consume(app)
    final = (await admin.get(f'/api/work/tasks/{task["id"]}/runs/{run["id"]}')).json()
    assert final['status'] == 'completed', final
    assert '你好' in final['text']
    assert final['usage'] == {'input_tokens': 17, 'output_tokens': 3, 'status': 'known'}
    async with app.state.container.database.sessions() as session:
        children = (
            await session.scalars(select(Run).where(Run.payload['parent_run_id'].as_string() == run['id']))
        ).all()
        leases = (await session.scalars(select(WorkSandboxLease))).all()
        assert len(children) == 1 and all(item.status == 'completed' for item in children)
        assert all(item.resource_type == 'work_agent_model' for item in children)
        assert not leases
        assert await session.scalar(text('SELECT count(*) FROM work_checkpoints.checkpoints')) > 0
    detail = (await admin.get(f'/api/work/tasks/{task["id"]}')).json()
    assert detail['execution_state'] == 'completed'
    assert [item['role'] for item in detail['messages']] == ['user', 'assistant']
    assert len(workspace_provider.requests) == 1
    initial_tools = [item['function']['name'] for item in workspace_provider.requests[0].get('tools', [])]
    assert 'run_python' not in initial_tools and 'load_tools' in initial_tools
    assert (await admin.get('/api/usage')).json()['used_tokens'] == 20


async def test_model_controls_are_lossless_in_checkpoint_and_safe_in_postgres_projections(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
) -> None:
    model_id = await workspace_model(admin, workspace_provider, 'workspace-controls')
    created = await admin.post(
        '/api/work/tasks',
        json={
            'client_request_id': str(uuid4()),
            'model_id': model_id,
            'goal': '检查原始字符',
        },
    )
    assert created.status_code == 201, created.text
    task = created.json()
    run = await turn(admin, task, '检查原始字符', initial=True)
    await consume(app)
    final = (await admin.get(f'/api/work/tasks/{task["id"]}/runs/{run["id"]}')).json()
    assert final['status'] == 'completed', final
    assert '\\u0000' in final['text'] and '\x00' not in final['text']
    async with app.state.container.database.sessions() as session:
        children = (await session.scalars(select(Run).where(Run.resource_type == 'work_agent_model'))).all()
        assert len(children) == 1
        for child in children:
            assert '\x00' not in child.text
            assert '\x00' in json.loads(child.result['agent_message_json'])['content']
        payloads = (await session.scalars(text('SELECT checkpoint FROM work_checkpoints.checkpoints'))).all()
        assert payloads


@pytest.mark.skipif(
    not os.getenv('ZHIHENG_TEST_LIVE_MODEL_CONFIG'), reason='Private live model smoke opt-in is required'
)
async def test_live_model_generates_and_publishes_verified_artifact(
    admin: httpx.AsyncClient,
    app: FastAPI,
    settings: Settings,
) -> None:
    configuration_path = Path(os.environ['ZHIHENG_TEST_LIVE_MODEL_CONFIG'])
    configuration = json.loads(await asyncio.to_thread(configuration_path.read_text))
    connection = await admin.post(
        '/api/models/connections',
        json={
            'name': 'Isolated live model smoke',
            'base_url': configuration['base_url'],
            'api_key': configuration['api_key'],
        },
    )
    assert connection.status_code == 201, connection.status_code
    model = await admin.post(
        '/api/models',
        json={
            'name': 'Isolated live model smoke',
            'connection_id': connection.json()['id'],
            'upstream_model': configuration['upstream_model'],
            'max_output_tokens': 2048,
            'context_window_tokens': configuration.get('context_window_tokens'),
        },
    )
    assert model.status_code == 201, model.status_code
    await enable_free_billing(admin)
    goal = '使用真实 Python 读取上传 CSV，计算 amount 列总和，生成 outputs/total.txt，内容严格为 total=200 加换行。发布这个成果。不制作其他文件；完成后简短报告真实结果。'
    created = await admin.post(
        '/api/work/tasks',
        json={
            'client_request_id': str(uuid4()),
            'model_id': model.json()['id'],
            'goal': goal,
        },
    )
    assert created.status_code == 201, created.text
    task = created.json()
    uploaded = await admin.post(
        f'/api/work/tasks/{task["id"]}/files',
        params={'filename': 'amount.csv'},
        content=b'department,amount\nResearch,120\nSales,80\n',
        headers={'content-type': 'application/octet-stream'},
    )
    assert uploaded.status_code == 201, uploaded.text
    task = uploaded.json()
    run = await turn(admin, task, goal, initial=True)
    await consume(app, seconds=270)
    final = (await admin.get(f'/api/work/tasks/{task["id"]}/runs/{run["id"]}')).json()
    detail = (await admin.get(f'/api/work/tasks/{task["id"]}')).json()
    if detail['execution_state'] == 'waiting_approval':
        run = await approve_pending_sandbox_operation(admin, task['id'], 'run_python')
        await consume(app, seconds=270)
        final = (await admin.get(f'/api/work/tasks/{task["id"]}/runs/{run["id"]}')).json()
        detail = (await admin.get(f'/api/work/tasks/{task["id"]}')).json()
    if final['status'] != 'completed' and (final.get('error') or {}).get('code') == 'work_model_failed':
        resumed = await admin.post(
            f'/api/work/tasks/{task["id"]}/runs',
            json={
                'client_request_id': str(uuid4()),
                'expected_version': detail['version'],
                'resume': True,
            },
        )
        assert resumed.status_code == 202, resumed.text
        await consume(app, seconds=270)
        final = (await admin.get(f'/api/work/tasks/{task["id"]}/runs/{resumed.json()["id"]}')).json()
        detail = (await admin.get(f'/api/work/tasks/{task["id"]}')).json()
    async with app.state.container.database.sessions() as session:
        children = (await session.scalars(select(Run).where(Run.resource_type == 'work_agent_model'))).all()
        diagnostics = {
            'final': final,
            'steps': [
                {'name': step['name'], 'status': step['status'], 'summary': step['summary']} for step in detail['steps']
            ],
            'children': [
                {
                    'status': child.status,
                    'error': child.error_code,
                    'text_chars': len(child.text),
                    'reasoning_chars': len(child.reasoning),
                    'finish_reason': child.finish_reason,
                    'input_tokens': child.input_tokens,
                    'output_tokens': child.output_tokens,
                }
                for child in children
            ],
        }
    await asyncio.to_thread(
        configuration_path.with_suffix('.result.json').write_text, json.dumps(diagnostics, ensure_ascii=False)
    )
    assert final['status'] == 'completed', diagnostics
    artifact = next(item for item in detail['artifacts'] if item['logical_path'] == 'outputs/total.txt')
    response = await admin.get(f'/api/work/tasks/{task["id"]}/artifacts/{artifact["id"]}/download')
    assert response.status_code == 200 and response.content == b'total=200\n'
    assert any(item['name'] == 'run_python' and item['status'] == 'succeeded' for item in detail['steps'])
    assert all(item.status == 'closed' for item in (await leases_for(app)))


async def leases_for(app: FastAPI) -> list[WorkSandboxLease]:
    async with app.state.container.database.sessions() as session:
        return list((await session.scalars(select(WorkSandboxLease))).all())


@pytest.mark.skipif(not all(os.getenv(key) for key in SANDBOX_VARIABLES), reason='Real OpenSandbox opt-in is required')
async def test_real_office_artifacts_preview_and_immutable_continuation(  # noqa: PLR0915
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
) -> None:
    model_id = await workspace_model(admin, workspace_provider, 'workspace-office')
    created = await admin.post(
        '/api/work/tasks',
        json={
            'client_request_id': str(uuid4()),
            'model_id': model_id,
            'goal': 'CSV OFFICE TASK',
        },
    )
    assert created.status_code == 201, created.text
    task = created.json()
    source = b'department,amount\nResearch,120\nSales,80\n'
    uploaded = await admin.post(
        f'/api/work/tasks/{task["id"]}/files',
        params={'filename': 'amount.csv'},
        content=source,
        headers={'content-type': 'application/octet-stream'},
    )
    assert uploaded.status_code == 201, uploaded.text
    task = uploaded.json()
    await turn(admin, task, 'CSV OFFICE TASK', initial=True)
    await consume(app, seconds=150)
    first = await approve_pending_sandbox_operation(admin, task['id'], 'run_python')
    await consume(app, seconds=150)
    snapshot = (await admin.get(f'/api/work/tasks/{task["id"]}/runs/{first["id"]}')).json()
    assert snapshot['status'] == 'completed', snapshot
    task = (await admin.get(f'/api/work/tasks/{task["id"]}')).json()
    assert task['execution_state'] == 'completed'
    assert {item['logical_path'] for item in task['artifacts']} == {'outputs/amount.xlsx', 'outputs/report.docx'}
    originals = {}
    for artifact in task['artifacts']:
        assert artifact['version'] == 1 and artifact['validation']['valid'] is True and artifact['preview_file_id']
        path = f'/api/work/tasks/{task["id"]}/artifacts/{artifact["id"]}'
        downloaded = await admin.get(path + '/download')
        preview = await admin.get(path + '/preview')
        assert downloaded.status_code == preview.status_code == 200
        assert preview.content.startswith(b'%PDF-') and preview.headers['content-type'] == 'application/pdf'
        originals[artifact['logical_path']] = (artifact, downloaded.content)
    assert_office_content(originals)
    code_step = next(item for item in task['steps'] if item['name'] == 'run_python')
    assert '\x00' not in code_step['result']['data']['stdout']
    assert '\\u0000' in code_step['result']['data']['stdout']
    await turn(admin, task, 'REVISION: update the Word report and preserve the spreadsheet')
    await consume(app, seconds=150)
    second = await approve_pending_sandbox_operation(admin, task['id'], 'run_python')
    await consume(app, seconds=150)
    current = (await admin.get(f'/api/work/tasks/{task["id"]}/runs/{second["id"]}')).json()
    assert current['status'] == 'completed', current
    task = (await admin.get(f'/api/work/tasks/{task["id"]}')).json()
    updated = next(item for item in task['artifacts'] if item['logical_path'] == 'outputs/report.docx')
    assert updated['version'] == 2 and updated['id'] != originals['outputs/report.docx'][0]['id']
    revised = await admin.get(f'/api/work/tasks/{task["id"]}/artifacts/{updated["id"]}/download')
    assert 'Revision two:' in office_xml_text(revised.content, 'word/document.xml')
    for path, (artifact, content) in originals.items():
        old = await admin.get(f'/api/work/tasks/{task["id"]}/artifacts/{artifact["id"]}/download')
        assert old.status_code == 200 and old.content == content
        if path.endswith('.xlsx'):
            same = next(item for item in task['artifacts'] if item['logical_path'] == path)
            assert same['id'] == artifact['id'] and same['version'] == 1
    original_download = await admin.get(f'/api/work/tasks/{task["id"]}/inputs/{task["inputs"][0]["file_id"]}/download')
    assert original_download.content == source
    async with app.state.container.database.sessions() as session:
        leases = (await session.scalars(select(WorkSandboxLease))).all()
        assert len(leases) == 2 and all(lease.status == 'closed' for lease in leases)
        children = (await session.scalars(select(Run).where(Run.resource_type == 'work_agent_model'))).all()
        assert children and all(child.status == 'completed' for child in children)
        assert all(child.usage_status == 'known' for child in children)


def assert_office_content(originals: dict[str, tuple[dict[str, object], bytes]]) -> None:
    with zipfile.ZipFile(io.BytesIO(originals['outputs/amount.xlsx'][1])) as archive:
        sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
    namespace = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    rows = [tuple(''.join(cell.itertext()) for cell in row) for row in sheet.findall('x:sheetData/x:row', namespace)]
    assert rows == [('department', 'amount'), ('Research', '120'), ('Sales', '80'), ('Total', '200')]
    assert 'Total amount: 200' in office_xml_text(originals['outputs/report.docx'][1], 'word/document.xml')


def office_xml_text(content: bytes, path: str) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        document = ET.fromstring(archive.read(path))
    return ''.join(document.itertext())


async def test_work_use_does_not_grant_execute_code(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
) -> None:
    model_id = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    await grant(app, *grants('platform:work', 'create', 'use', 'update'))
    async with member(app) as client:
        accepted = await client.post(
            '/api/work/tasks',
            json={
                'client_request_id': str(uuid4()),
                'model_id': model_id,
                'goal': 'ordinary task',
            },
        )
        assert accepted.status_code == 201, accepted.text
        options = await client.get('/api/work/options')
        assert options.status_code == 200 and options.json()['can_execute_code'] is False
        task = accepted.json()
        run = await turn(client, task, str(task['goal']), initial=True)
        await consume(app)
        final = (await client.get(f'/api/work/tasks/{task["id"]}/runs/{run["id"]}')).json()
        assert final['status'] == 'completed', final
    assert workspace_provider.requests
    assert all(
        'run_python' not in [item['function']['name'] for item in request.get('tools', [])]
        for request in workspace_provider.requests
    )


@pytest.mark.skipif(not all(os.getenv(key) for key in SANDBOX_VARIABLES), reason='Real OpenSandbox opt-in is required')
async def test_agent_repairs_rejected_empty_output_and_publishes_successfully(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
) -> None:
    model_id = await workspace_model(admin, workspace_provider, 'workspace-repair')
    created = await admin.post(
        '/api/work/tasks',
        json={
            'client_request_id': str(uuid4()),
            'model_id': model_id,
            'goal': 'REPAIR TASK',
            'approval_mode': 'auto',
        },
    )
    assert created.status_code == 201, created.text
    task = created.json()
    run = await turn(admin, task, 'REPAIR TASK', initial=True)
    await consume(app, seconds=150)
    snapshot = (await admin.get(f'/api/work/tasks/{task["id"]}/runs/{run["id"]}')).json()
    assert snapshot['status'] == 'completed', snapshot
    task = (await admin.get(f'/api/work/tasks/{task["id"]}')).json()
    assert task['execution_state'] == 'completed'
    publications = [step for step in task['steps'] if step['name'] == 'publish_outputs']
    assert sorted(step['status'] for step in publications) == ['failed', 'succeeded']
    failed = next(step for step in publications if step['status'] == 'failed')
    assert failed['result']['data']['rejected'][0]['code'] == 'work_artifact_empty'
    assert len(task['artifacts']) == 1 and task['artifacts'][0]['version'] == 1
    artifact = task['artifacts'][0]
    downloaded = await admin.get(f'/api/work/tasks/{task["id"]}/artifacts/{artifact["id"]}/download')
    assert downloaded.status_code == 200 and downloaded.content == b'repaired report'
    async with app.state.container.database.sessions() as session:
        leases = (await session.scalars(select(WorkSandboxLease))).all()
        assert len(leases) == 1 and leases[0].status == 'closed'


async def sandbox_queue_clients(
    stack: AsyncExitStack, app: FastAPI, admin: httpx.AsyncClient, count: int
) -> list[httpx.AsyncClient]:
    clients = [admin]
    for index in range(count - 1):
        username = f'runner-queue-{index}'
        async with app.state.container.database.sessions.begin() as session:
            await app.state.container.accounts.create_user(
                session, username=username, password='Willow6!SnowPond', is_admin=True
            )
        client = await stack.enter_async_context(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
        )
        login = await client.post('/api/auth/login', json={'username': username, 'password': 'Willow6!SnowPond'})
        assert login.status_code == 200, login.text
        clients.append(client)
    return clients


async def sandbox_queue_task(client: httpx.AsyncClient, model_id: str) -> dict[str, object]:
    result = await client.post(
        '/api/work/tasks',
        json={'client_request_id': str(uuid4()), 'model_id': model_id, 'goal': '验证代码执行'},
    )
    assert result.status_code == 201, result.text
    return result.json()


async def wait_until_sandbox_queued(client: httpx.AsyncClient, run_path: str) -> None:
    async with asyncio.timeout(15):
        while True:
            progress = await client.get(run_path + '/progress')
            assert progress.status_code == 200, progress.text
            if progress.json()['execution_state'] == 'waiting_sandbox':
                return
            await asyncio.sleep(0.1)


async def sandbox_queue_result(client: httpx.AsyncClient, run_path: str) -> dict[str, object]:
    async with asyncio.timeout(40):
        while True:
            response = await client.get(run_path)
            assert response.status_code == 200, response.text
            snapshot = response.json()
            if snapshot['status'] in {'completed', 'failed', 'cancelled', 'interrupted'}:
                return snapshot
            await asyncio.sleep(0.1)


async def wait_until_sandbox_active(
    client: httpx.AsyncClient, task_id: object, run_id: object, entered: set[str]
) -> None:
    async with asyncio.timeout(45):
        while task_id not in entered:
            result = await client.get(f'/api/work/tasks/{task_id}/runs/{run_id}')
            assert result.status_code == 200, result.text
            snapshot = result.json()
            assert snapshot['status'] in {'pending', 'running'}, snapshot
            await asyncio.sleep(0.15)


async def release_waiting_sandboxes(
    app: FastAPI,
    holders: list[str],
    waiting_ids: set[str],
    hold: dict[str, asyncio.Event],
    entered: set[str],
    activated: asyncio.Event,
) -> None:
    started: set[str] = set()
    for released, holder in enumerate(holders[: len(waiting_ids)], start=1):
        activated.clear()
        hold[holder].set()
        await asyncio.wait_for(activated.wait(), timeout=45)
        now_started = entered & waiting_ids
        assert len(now_started - started) == 1
        started = now_started
        occupied = [row for row in await leases_for(app) if row.status != 'closed']
        assert len(occupied) == 4
        assert {str(row.task_id) for row in occupied} == set(holders[released:]) | started
    assert started == waiting_ids


@pytest.mark.skipif(
    os.getenv('DAIP_TEST_SANDBOX_QUEUE') != '1' or not all(os.getenv(key) for key in SANDBOX_VARIABLES),
    reason='Dedicated real OpenSandbox queue test is required',
)
@pytest.mark.parametrize(
    ('waiting_count', 'cancel_one'),
    [(1, False), (4, False), (4, True)],
    ids=['one-waits', 'four-wait', 'four-wait-one-cancelled'],
)
async def test_workspace_tasks_wait_for_real_sandboxes_to_close(  # noqa: PLR0915 - keep queue and cleanup assertions in one scenario
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    waiting_count: int,
    cancel_one: bool,
) -> None:
    container = app.state.container
    assert container.work_agent.context.policy.sandbox_max_concurrent == 4
    model_id = await workspace_model(admin, workspace_provider, 'workspace-queue')
    entered: set[str] = set()
    activated = asyncio.Event()
    hold: dict[str, asyncio.Event] = {}
    command = WorkspaceTools._command

    async def gated(work: WorkspaceTools, arguments: dict[str, object], *, python: bool) -> dict[str, object]:
        identifier = str(work.claim.resource_id)
        await work._sandbox()
        entered.add(identifier)
        activated.set()
        await hold[identifier].wait()
        return await command(work, arguments, python=python)

    def response(body: dict[str, object]) -> dict[str, object]:
        if 'run_python' not in {item['function']['name'] for item in body.get('tools', [])}:
            return WorkspaceProvider.tool('load_tools', {'groups': ['python']}, 'load')
        if not any('sandbox ok' in str(item['content']) for item in body['messages'] if item['role'] == 'tool'):
            return WorkspaceProvider.tool('run_python', {'code': "print('sandbox ok')"}, 'execute')
        return {'role': 'assistant', 'content': '已从当前沙盒取得结果。'}

    monkeypatch.setattr(WorkspaceTools, '_command', gated)
    monkeypatch.setattr(workspace_provider, 'response', response)
    async with AsyncExitStack() as stack:
        clients = await sandbox_queue_clients(stack, app, admin, 4 + waiting_count)
        tasks = [await sandbox_queue_task(client, model_id) for client in clients]
        hold.update((task['id'], asyncio.Event()) for task in tasks)
        await turn(clients[0], tasks[0], tasks[0]['goal'], initial=True)
        worker = asyncio.create_task(consume(app, seconds=280))
        try:
            first = await approve_pending_sandbox_operation(clients[0], tasks[0]['id'], 'run_python')
            await wait_until_sandbox_active(clients[0], tasks[0]['id'], first['id'], entered)
            for client, task in zip(clients[1:4], tasks[1:4], strict=True):
                await turn(client, task, task['goal'], initial=True)
                run = await approve_pending_sandbox_operation(client, task['id'], 'run_python')
                await wait_until_sandbox_active(client, task['id'], run['id'], entered)

            queued = []
            for client, task in zip(clients[4:], tasks[4:], strict=True):
                await turn(client, task, task['goal'], initial=True)
                run = await approve_pending_sandbox_operation(client, task['id'], 'run_python')
                queued.append((client, task['id'], f'/api/work/tasks/{task["id"]}/runs/{run["id"]}'))
            await asyncio.gather(*(wait_until_sandbox_queued(client, path) for client, _, path in queued))
            before = await leases_for(app)
            assert len(before) == 4 and all(row.status == 'active' and row.sandbox_id for row in before)
            assert entered.isdisjoint(task_id for _, task_id, _ in queued)

            if cancel_one:
                client, _, path = queued.pop(0)
                stopped = await client.post(path + '/cancel', json={})
                assert stopped.status_code == 200, stopped.text
                assert (await sandbox_queue_result(client, path))['status'] == 'cancelled'

            waiting_ids = {task_id for _, task_id, _ in queued}
            await release_waiting_sandboxes(
                app, [task['id'] for task in tasks[:4]], waiting_ids, hold, entered, activated
            )
            for task_id in waiting_ids:
                hold[task_id].set()
            for client, _, path in queued:
                snapshot = await sandbox_queue_result(client, path)
                assert snapshot['status'] == 'completed' and '当前沙盒取得结果' in snapshot['text'], snapshot
        finally:
            for event in hold.values():
                event.set()
            await worker

        after = await leases_for(app)
        assert {str(row.task_id) for row in after} == {task['id'] for task in tasks[:4]} | waiting_ids
        assert len(after) == 4 + len(waiting_ids)
        assert all(row.status == 'closed' for row in after)


@pytest.mark.parametrize('decision', ['approve', 'reject'])
async def test_tool_approval_resumes_checkpoint_once(  # noqa: PLR0915
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
) -> None:
    calls = []
    code = "print('approved operation')"
    dispatch = WorkspaceTools._dispatch
    real_sandbox = all(os.getenv(key) for key in SANDBOX_VARIABLES)

    async def observe(work: WorkspaceTools, name: str, arguments: dict[str, object]) -> dict[str, object]:
        if name == 'run_python':
            calls.append(arguments['code'])
            if not real_sandbox:
                return {'success': True, 'data': {'stdout': 'approved operation'}}
        return await dispatch(work, name, arguments)

    def respond(body: dict[str, object]) -> dict[str, object]:
        available = {item['function']['name'] for item in body.get('tools', [])}
        if 'run_python' not in available:
            return WorkspaceProvider.tool('load_tools', {'groups': ['python']}, 'load')
        if any(item.get('tool_call_id') == 'execute' for item in body['messages'] if item['role'] == 'tool'):
            return {'role': 'assistant', 'content': '处理已确认的操作。'}
        return WorkspaceProvider.tool('run_python', {'code': code}, 'execute')

    monkeypatch.setattr(workspace_provider, 'response', respond)
    monkeypatch.setattr(WorkspaceTools, '_dispatch', observe)
    model_id = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    created = await admin.post(
        '/api/work/tasks',
        json={'client_request_id': str(uuid4()), 'model_id': model_id, 'approval_mode': 'auto'},
    )
    assert created.status_code == 201, created.text
    task = created.json()
    path = f'/api/work/tasks/{task["id"]}'
    await turn(admin, task, '运行测试代码')
    await consume(app)
    task = (await admin.get(path)).json()
    assert task['execution_state'] == 'waiting_approval', task
    assert task['current_run_id'] is None
    assert calls == []
    step = next(step for step in task['steps'] if step['kind'] == 'approval')
    (action,) = step['details']['actions']
    assert step['details']['actions'][action]['arguments']['code'] == code
    body = {'client_request_id': str(uuid4()), 'expected_version': task['version'], 'resume': True}
    skipped = await admin.post(path + '/runs', json=body)
    assert skipped.status_code == 409, skipped.text
    body['approval'] = {'step_id': step['id'], 'decisions': {action: decision}}
    request_path = path + '/runs'
    await grant(app, *grants('platform:work', 'use'))
    async with member(app) as other:
        forbidden = await other.post(request_path, json=body)
        assert forbidden.status_code in {403, 404}, forbidden.text
    lost, accepted = await asyncio.gather(
        admin.post(
            request_path,
            json={
                **body,
                'client_request_id': str(uuid4()),
                'approval': {'step_id': step['id'], 'decisions': {'f' * 64: 'approve'}},
            },
        ),
        admin.post(request_path, json=body),
    )
    assert lost.status_code == 409, lost.text
    assert accepted.status_code == 202, accepted.text
    replay = await admin.post(request_path, json=body)
    assert replay.status_code == 202 and replay.json()['id'] == accepted.json()['id'], replay.text
    await consume(app)
    task = (await admin.get(path)).json()
    assert task['execution_state'] == 'completed', (
        [(s['kind'], s['name'], s['status'], s['details']) for s in task['steps']],
        [(m['status'], m['error']) for m in task['messages']],
        workspace_provider.requests[-1]['messages'][-4:],
    )
    assert calls == ([code] if decision == 'approve' else [])
    approval = next(step for step in task['steps'] if step['kind'] == 'approval')
    assert approval['result']['decisions'] == {action: decision}
    assert approval['result']['resume_run_id'] == accepted.json()['id']
    assert approval['result']['actor_id'] == task['owner_id']
    assert any(
        step['name'] == 'run_python' and step['status'] == ('succeeded' if decision == 'approve' else 'failed')
        for step in task['steps']
    )
    if decision == 'approve':
        code_step = next(step for step in task['steps'] if step['name'] == 'run_python')
        assert 'approved operation' in code_step['result']['data']['stdout']
    stale = await admin.post(request_path, json={**body, 'client_request_id': str(uuid4())})
    assert stale.status_code == 409, stale.text


@pytest.mark.parametrize('mode', ['confirm', 'auto'])
async def test_approval_modes_review_parallel_calls_individually(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    calls = []
    original_dispatch = WorkspaceTools._dispatch

    async def dispatch(work: WorkspaceTools, name: str, arguments: dict[str, object]) -> dict[str, object]:
        if name in {'run_python', 'write_file'}:
            calls.append(name)
            return {'success': True, 'data': {}}
        return await original_dispatch(work, name, arguments)

    def respond(body: dict[str, object]) -> dict[str, object]:
        tools = {item['function']['name'] for item in body.get('tools', [])}
        if not {'run_python', 'write_file'} <= tools:
            return WorkspaceProvider.tool('load_tools', {'groups': ['python', 'files']}, 'load')
        if any(item.get('tool_call_id') == 'script' for item in body['messages']):
            return {'role': 'assistant', 'content': '已处理审批结果。'}
        python = WorkspaceProvider.tool('run_python', {'code': 'print(42)'}, 'script')
        file = WorkspaceProvider.tool('write_file', {'path': 'working/note.txt', 'content': 'QA'}, 'write')
        return {**python, 'tool_calls': python['tool_calls'] + file['tool_calls']}

    monkeypatch.setattr(workspace_provider, 'response', respond)
    monkeypatch.setattr(WorkspaceTools, '_dispatch', dispatch)
    model_id = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    created = await admin.post('/api/work/tasks', json={'client_request_id': str(uuid4()), 'model_id': model_id})
    assert created.status_code == 201, created.text
    task = created.json()
    assert task['configuration']['approval_mode'] == 'confirm'
    path = f'/api/work/tasks/{task["id"]}'
    updated = await admin.patch(path, json={'expected_version': task['version'], 'approval_mode': mode})
    assert updated.status_code == 200, updated.text
    await turn(admin, updated.json(), '写入备注并运行 Python')
    await consume(app)
    task = (await admin.get(path)).json()
    assert task['execution_state'] == 'waiting_approval' and calls == []
    step = next(item for item in task['steps'] if item['kind'] == 'approval')
    actions = step['details']['actions']
    expected = {'run_python', 'write_file'} if mode == 'confirm' else {'run_python'}
    assert {item['name'] for item in actions.values()} == expected
    decisions = {key: 'reject' if action['name'] == 'run_python' else 'approve' for key, action in actions.items()}
    accepted = await admin.post(
        path + '/runs',
        json={
            'client_request_id': str(uuid4()),
            'expected_version': task['version'],
            'resume': True,
            'approval': {'step_id': step['id'], 'decisions': decisions},
        },
    )
    assert accepted.status_code == 202, accepted.text
    await consume(app)
    task = (await admin.get(path)).json()
    assert task['execution_state'] == 'completed', task
    assert calls == ['write_file']


@pytest.mark.parametrize('decision', ['approve', 'reject'])
async def test_sandbox_turn_approval_covers_later_calls_and_expires(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
) -> None:
    executed = []
    original_dispatch = WorkspaceTools._dispatch
    real_sandbox = all(os.getenv(key) for key in SANDBOX_VARIABLES)

    async def observe(work: WorkspaceTools, name: str, arguments: dict[str, object]) -> dict[str, object]:
        if name in {'run_python', 'execute'}:
            executed.append(name)
            if not real_sandbox:
                return {'success': True, 'data': {}}
        return await original_dispatch(work, name, arguments)

    def respond(body: dict[str, object]) -> dict[str, object]:
        messages = body['messages']
        index = max(i for i, m in enumerate(messages) if m['role'] == 'user')
        outputs = {m.get('tool_call_id') for m in messages[index + 1 :] if m['role'] == 'tool'}
        tools = {item['function']['name'] for item in body.get('tools', [])}
        if not {'run_python', 'execute'} <= tools:
            return WorkspaceProvider.tool('load_tools', {'groups': ['python', 'shell']}, 'load')
        if 'python-first' not in outputs:
            return WorkspaceProvider.tool('run_python', {'code': 'print(42)'}, 'python-first')
        if 'shell-second' not in outputs:
            return WorkspaceProvider.tool('execute', {'command': 'printf sandbox-ok'}, 'shell-second')
        if 'python-third' not in outputs:
            return WorkspaceProvider.tool('run_python', {'code': 'print(43)'}, 'python-third')
        return {'role': 'assistant', 'content': '已处理本轮沙盒操作。'}

    monkeypatch.setattr(WorkspaceTools, '_dispatch', observe)
    monkeypatch.setattr(workspace_provider, 'response', respond)
    model_id = await workspace_model(admin, workspace_provider, 'workspace-greeting')
    created = await admin.post('/api/work/tasks', json={'client_request_id': str(uuid4()), 'model_id': model_id})
    assert created.status_code == 201, created.text
    task = created.json()
    path = f'/api/work/tasks/{task["id"]}'
    await turn(admin, task, '执行三个测试步骤')
    await consume(app)
    pending = (await admin.get(path)).json()
    assert pending['execution_state'] == 'waiting_approval' and executed == []
    step = next(item for item in pending['steps'] if item['kind'] == 'approval')
    accepted = await admin.post(
        path + '/runs',
        json={
            'client_request_id': str(uuid4()),
            'expected_version': pending['version'],
            'resume': True,
            'approval': {
                'step_id': step['id'],
                'scope': 'sandbox_turn',
                'decisions': dict.fromkeys(step['details']['actions'], decision),
            },
        },
    )
    assert accepted.status_code == 202, accepted.text
    await consume(app)
    finished = (await admin.get(path)).json()
    assert finished['execution_state'] == 'completed', finished
    assert executed == (['run_python', 'execute', 'run_python'] if decision == 'approve' else [])
    review = [item for item in finished['steps'] if item['kind'] == 'approval']
    assert len(review) == 1 and review[0]['result']['scope'] == 'sandbox_turn'
    await turn(admin, finished, '开始新的沙盒任务')
    await consume(app)
    second = (await admin.get(path)).json()
    assert second['execution_state'] == 'waiting_approval', second
    assert len([item for item in second['steps'] if item['kind'] == 'approval']) == 2
    assert executed == (['run_python', 'execute', 'run_python'] if decision == 'approve' else [])


@pytest.mark.parametrize(
    ('question', 'answer', 'expected'),
    [
        ({'question': '按什么口径统计？'}, {'text': '以回款为准'}, '以回款为准'),
        (
            {
                'kind': 'choice',
                'question': '如何处理缺失值？',
                'options': ['排除', '插值'],
                'recommended': '排除',
                'reason': '缺少三天数据',
            },
            {'choices': ['排除'], 'text': '注明原因'},
            '排除 · 注明原因',
        ),
        (
            {'kind': 'choice', 'question': '分析哪些指标？', 'multiple': True, 'options': ['销量', '毛利', '增幅']},
            {'choices': ['销量', '毛利']},
            '销量 · 毛利',
        ),
        (
            {'kind': 'plan', 'question': '是否采用此计划？', 'steps': ['核对', '汇总']},
            {'confirm_plan': True},
            '按此计划继续',
        ),
    ],
)
async def test_ask_user_pauses_and_resumes_exact_tool_call(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    monkeypatch: pytest.MonkeyPatch,
    question: dict,
    answer: dict,
    expected: str,
) -> None:
    def respond(body: dict) -> dict:
        replies = [m for m in body['messages'] if m.get('tool_call_id') == 'ask-1']
        if not replies:
            assert 'ask_user' in {tool['function']['name'] for tool in body['tools']}
            return WorkspaceProvider.tool('ask_user', question, 'ask-1')
        assert len(replies) == 1
        value = json.loads(replies[0]['content'])['data']
        assert value['question'] == question['question']
        assert value['answer'].items() >= answer.items()
        return {'role': 'assistant', 'content': '已按回复处理'}

    model = await workspace_model(admin, workspace_provider, 'workspace-ask')
    monkeypatch.setattr(workspace_provider, 'response', respond)
    workspace_provider.requests.clear()
    created = await admin.post('/api/work/tasks', json={'client_request_id': str(uuid4()), 'model_id': model})
    path = '/api/work/tasks/' + created.json()['id']
    await turn(admin, created.json(), '整理这份月报')
    await consume(app)
    paused = (await admin.get(path)).json()
    assert paused['execution_state'] == 'waiting_input', paused
    assert not paused['current_run_id'] and len(workspace_provider.requests) == 1
    step = next(item for item in paused['steps'] if item['kind'] == 'question')
    assert step['status'] == 'pending' and step['details']['question']['question'] == question['question']
    base = {'expected_version': paused['version'], 'resume': True, 'client_request_id': str(uuid4())}
    assert (await admin.post(path + '/runs', json=base)).status_code == 409
    invalid = {**base, 'answer': {'step_id': step['id'], 'choices': ['不存在']}}
    assert (await admin.post(path + '/runs', json=invalid)).status_code == 422
    body = {**base, 'answer': {'step_id': step['id'], **answer}}
    response = await admin.post(path + '/runs', json=body)
    assert response.status_code == 202, response.text
    assert (await admin.post(path + '/runs', json=body)).json()['id'] == response.json()['id']
    assert (await admin.post(path + '/runs', json={**body, 'client_request_id': str(uuid4())})).status_code == 409
    await consume(app)
    final = (await admin.get(path)).json()
    assert final['execution_state'] == 'completed', final
    goal, prompt, reply, result = [m['content'] for m in final['messages']]
    assert (goal, reply, result) == ('整理这份月报', expected, '已按回复处理')
    assert prompt.startswith(question['question'])
    assert all(value in prompt for value in [*question.get('steps', []), *question.get('options', [])])
    assert (
        len(
            {
                json.JSONDecoder().raw_decode(request['messages'][0]['content'].split('任务目标与资料：\n')[1])[0][
                    'request_datetime'
                ]
                for request in workspace_provider.requests
            }
        )
        == 1
    )
    assert len(workspace_provider.requests) == 2
    assert await leases_for(app) == []


async def test_ask_user_keeps_sandbox_permission_separate(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = await workspace_model(admin, workspace_provider, 'workspace-question-scope')
    executed = []
    dispatch = WorkspaceTools._dispatch

    async def observe(work: WorkspaceTools, name: str, arguments: dict[str, object]) -> dict:
        if name == 'run_python':
            executed.append(arguments['code'])
            return {'success': True, 'data': {}}
        return await dispatch(work, name, arguments)

    def respond(body: dict) -> dict:
        outputs = {m['tool_call_id'] for m in body['messages'] if m['role'] == 'tool'}
        if 'plan' not in outputs:
            return WorkspaceProvider.tool(
                'ask_user', {'kind': 'plan', 'question': '分两次统计？', 'steps': ['核对', '统计']}, 'plan'
            )
        if 'load' not in outputs:
            return WorkspaceProvider.tool('load_tools', {'groups': ['python']}, 'load')
        if 'check' not in outputs:
            return WorkspaceProvider.tool('run_python', {'code': 'print(1)'}, 'check')
        if 'confirm' not in outputs:
            return WorkspaceProvider.tool('ask_user', {'question': '发现缺失值，按什么口径统计？'}, 'confirm')
        if 'compute' not in outputs:
            return WorkspaceProvider.tool('run_python', {'code': 'print(2)'}, 'compute')
        return {'role': 'assistant', 'content': '已完成统计'}

    monkeypatch.setattr(WorkspaceTools, '_dispatch', observe)
    monkeypatch.setattr(workspace_provider, 'response', respond)
    created = (await admin.post('/api/work/tasks', json={'client_request_id': str(uuid4()), 'model_id': model})).json()
    path = '/api/work/tasks/' + created['id']
    await turn(admin, created, '统计销售额，先给我看计划')
    for index, kind in enumerate(('question', 'approval', 'question')):
        await consume(app)
        current = (await admin.get(path)).json()
        pending = [s for s in current['steps'] if s['status'] == 'pending']
        assert len(pending) == 1 and pending[0]['kind'] == kind, current['execution_state']
        step = pending[0]
        reply = {'client_request_id': str(uuid4()), 'expected_version': current['version'], 'resume': True}
        if kind == 'question':
            reply['answer'] = {
                'step_id': step['id'],
                **({'confirm_plan': True} if index == 0 else {'text': '排除缺失值'}),
            }
        else:
            assert not executed
            invalid = await admin.post(
                path + '/runs', json={**reply, 'answer': {'step_id': step['id'], 'text': '同意'}}
            )
            assert invalid.status_code == 409
            reply['approval'] = {
                'step_id': step['id'],
                'decisions': dict.fromkeys(step['details']['actions'], 'approve'),
                'scope': 'sandbox_turn',
            }
        accepted = await admin.post(path + '/runs', json=reply)
        assert accepted.status_code == 202, accepted.text
    await consume(app)
    finished = (await admin.get(path)).json()
    assert finished['execution_state'] == 'completed', finished
    assert executed == ['print(1)', 'print(2)']


async def test_ask_user_repeated_or_parallel_question_does_not_run_sibling(
    admin: httpx.AsyncClient, app: FastAPI, workspace_provider: WorkspaceProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = await workspace_model(admin, workspace_provider, 'workspace-question-guard')

    def respond(body: dict) -> dict:
        outputs = {m['tool_call_id'] for m in body['messages'] if m['role'] == 'tool'}
        args = {'question': '按哪个月份统计？'}
        if 'mixed' not in outputs:
            ask = WorkspaceProvider.tool('ask_user', args, 'mixed')
            clock = WorkspaceProvider.tool('get_current_time', {}, 'clock')
            return {**ask, 'tool_calls': ask['tool_calls'] + clock['tool_calls']}
        if 'single' not in outputs:
            return WorkspaceProvider.tool('ask_user', args, 'single')
        if 'duplicate' not in outputs:
            return WorkspaceProvider.tool('ask_user', args, 'duplicate')
        return {'role': 'assistant', 'content': '采用十一月数据'}

    monkeypatch.setattr(workspace_provider, 'response', respond)
    created = (await admin.post('/api/work/tasks', json={'client_request_id': str(uuid4()), 'model_id': model})).json()
    path = '/api/work/tasks/' + created['id']
    await turn(admin, created, '统计销售额')
    await consume(app)
    current = (await admin.get(path)).json()
    assert current['execution_state'] == 'waiting_input', current
    assert not any(s['name'] == 'get_current_time' for s in current['steps'])
    step = next(s for s in current['steps'] if s['kind'] == 'question')
    reply = {
        'client_request_id': str(uuid4()),
        'expected_version': current['version'],
        'resume': True,
        'answer': {'step_id': step['id'], 'text': '十一月'},
    }
    assert (await admin.post(path + '/runs', json=reply)).status_code == 202
    await consume(app)
    finished = (await admin.get(path)).json()
    assert finished['execution_state'] == 'completed', finished
    assert len([s for s in finished['steps'] if s['kind'] == 'question']) == 1
