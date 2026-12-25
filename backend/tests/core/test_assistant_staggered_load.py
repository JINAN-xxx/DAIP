"""Opt-in shared assistant workload through the Console HTTP and Worker paths."""

import asyncio
import json
import os
from collections.abc import Iterator
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from socket import socket
from threading import Lock, Thread
from time import perf_counter, sleep
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from daip.api.main import HTTP_KEEP_ALIVE_SECONDS
from daip.bootstrap.container import Container
from daip.bootstrap.settings import Settings
from daip.runtime.contracts import TERMINAL_STATUSES
from daip.worker.main import build_worker
from tests.core.billing_support import enable_free_billing
from tests.core.integration.test_assistant_langchain import assistant
from tests.core.integration.test_assistant_plaza import approve_plaza
from tests.core.permission_support import generate_account_password, grants
from tests.core.test_concurrent_runs_load import _p95
from tests.core.workspace_provider import WorkspaceProvider

pytestmark = pytest.mark.skipif(os.getenv('ZHIHENG_LOAD_TEST') != '1', reason='Opt-in isolated load test')

WAVE_INTERVAL = 1.0
MODEL_DELAY = 1.2


@dataclass(frozen=True)
class LoadScenario:
    users: int
    wave_size: int
    client_limit: int
    worker_slots: int


class AssistantLoadProvider(WorkspaceProvider):
    def __init__(self) -> None:
        super().__init__()
        self.active = self.peak = 0
        self.lock = Lock()

    def response(self, body: dict[str, object]) -> dict[str, object]:
        messages = body['messages']
        assert isinstance(messages, list)
        last = next(item['content'] for item in reversed(messages) if item['role'] == 'user')
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            sleep(MODEL_DELAY)
            return {'role': 'assistant', 'content': f'回复 {last}'}
        finally:
            with self.lock:
                self.active -= 1


@pytest.fixture
def assistant_load_provider() -> Iterator[AssistantLoadProvider]:
    server = AssistantLoadProvider()
    server.socket.listen(128)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def _prepare_users(
    stack: AsyncExitStack, admin: httpx.AsyncClient, url: str, root: str, count: int
) -> list[tuple[httpx.AsyncClient, str]]:
    role = (
        (
            await admin.post(
                '/api/admin/roles',
                json={'name': 'Assistant load', 'permissions': sorted(grants('platform:agents', 'use'))},
            )
        )
        .raise_for_status()
        .json()
    )
    users = []
    for index in range(count):
        username = f'assistant-load-{index:02d}'
        password = generate_account_password(username)
        (
            await admin.post(
                '/api/admin/users', json={'username': username, 'password': password, 'role_ids': [role['id']]}
            )
        ).raise_for_status()
        user = await stack.enter_async_context(httpx.AsyncClient(base_url=url, timeout=60))
        auth = (
            await user.post('/api/auth/login', json={'username': username, 'password': password})
        ).raise_for_status()
        assert auth.json()['user']['is_admin'] is False
        created = await user.post(root, params={'plaza': 'true'}, json={'client_request_id': str(uuid4())})
        users.append((user, created.raise_for_status().json()['id']))
    return users


async def _assistant_turn(user: httpx.AsyncClient, root: str, index: int, turn: int) -> tuple[str, dict[str, float]]:
    message = f'样本-{index:02d}-第{turn}轮'
    timing = {}
    started = perf_counter()
    response = await user.post(f'{root}/runs', json={'client_request_id': str(uuid4()), 'message': message})
    timing['admission'] = perf_counter() - started
    if response.status_code != 202:
        return f'{message}: HTTP {response.status_code} {response.text[:200]}', timing
    run_id = response.json()['id']
    async with user.stream('GET', f'/api/runs/{run_id}/events') as stream:
        if stream.status_code != 200:
            return f'{message}: SSE HTTP {stream.status_code}', timing
        async for line in stream.aiter_lines():
            if not line.startswith('data: '):
                continue
            run = json.loads(line[6:])
            elapsed = perf_counter() - started
            if run['status'] != 'pending':
                timing.setdefault('queue', max(0.0, elapsed - timing['admission']))
            if run['text']:
                timing.setdefault('first_text', elapsed)
            if run['status'] in TERMINAL_STATUSES:
                timing['complete'] = elapsed
                if run['status'] == 'completed' and run['text'] == f'回复 {message}':
                    return '', timing
                return f'{message}: {run["status"]} {run.get("error")}', timing
    return f'{message}: SSE closed before terminal status', timing


async def _exercise(stack: AsyncExitStack, url: str, provider: AssistantLoadProvider, scenario: LoadScenario) -> None:
    admin = await stack.enter_async_context(httpx.AsyncClient(base_url=url, timeout=60))
    (
        await admin.post('/api/auth/login', json={'username': 'admin', 'password': 'Quartz7!RiverTide'})
    ).raise_for_status()
    connection = await admin.post(
        '/api/models/connections',
        json={
            'name': 'Assistant load provider',
            'base_url': f'http://127.0.0.1:{provider.server_port}/v1',
            'api_key': 'load-test-only',
        },
    )
    model = await admin.post(
        '/api/models',
        json={
            'name': 'Assistant load model',
            'connection_id': connection.raise_for_status().json()['id'],
            'upstream_model': 'workspace-greeting',
            'max_output_tokens': 64,
        },
    )
    await enable_free_billing(admin)
    configured = await assistant(admin, model.raise_for_status().json()['id'], name='错峰压测助手')
    base = f'/api/agents/{configured["id"]}'
    (await approve_plaza(admin, admin, base, configured['version'])).raise_for_status()
    root = base + '/conversations'
    users = await _prepare_users(stack, admin, url, root, scenario.users)

    gate = asyncio.Semaphore(scenario.client_limit)
    inflight = peak_inflight = 0

    async def staggered_turn(user: httpx.AsyncClient, cid: str, index: int, turn: int) -> tuple[str, dict[str, float]]:
        nonlocal inflight, peak_inflight
        await asyncio.sleep((index // scenario.wave_size) * WAVE_INTERVAL)
        async with gate:
            inflight += 1
            peak_inflight = max(peak_inflight, inflight)
            try:
                return await _assistant_turn(user, f'{root}/{cid}', index, turn)
            finally:
                inflight -= 1

    results = []
    for turn in (1, 2):
        results.extend(
            await asyncio.wait_for(
                asyncio.gather(*(staggered_turn(user, cid, i, turn) for i, (user, cid) in enumerate(users))),
                timeout=90,
            )
        )
    errors = [error for error, _ in results if error]
    fields = ('admission', 'queue', 'first_text', 'complete')
    metrics = {field: _p95([sample[field] for _, sample in results if field in sample]) for field in fields}
    print(
        json.dumps(
            {
                'users': len(users),
                'completed': len(results) - len(errors),
                'requests': len(results),
                'peak_inflight': peak_inflight,
                'peak_model_calls': provider.peak,
                'p95_ms': metrics,
                'errors': errors,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    assert not errors, errors
    assert scenario.wave_size <= peak_inflight <= scenario.client_limit
    assert 2 <= provider.peak <= scenario.worker_slots
    prompts = [
        tuple(item['content'] for item in request['messages'] if item['role'] == 'user')
        for request in provider.requests
        if request['model'] == 'workspace-greeting'
    ]
    for index, (user, cid) in enumerate(users):
        first, second = (f'样本-{index:02d}-第{turn}轮' for turn in (1, 2))
        own = (await user.get(f'{root}/{cid}')).raise_for_status().json()
        assert [item['content'] for item in own['turns']] == [first, second]
        assert prompts.count((first,)) == prompts.count((first, second)) == 1
        other_cid = users[(index + 1) % scenario.users][1]
        assert (await user.get(f'{root}/{other_cid}')).status_code == 404


@pytest.mark.parametrize(
    'scenario',
    [
        pytest.param(LoadScenario(20, 3, 20, 4), id='20-users'),
        pytest.param(LoadScenario(50, 10, 10, 10), id='50-users-10-concurrent'),
    ],
)
async def test_users_in_staggered_waves(
    app: FastAPI, settings: Settings, assistant_load_provider: AssistantLoadProvider, scenario: LoadScenario
) -> None:
    settings.provider_timeout_seconds = 30
    settings.lease_seconds = 30
    api = uvicorn.Server(
        uvicorn.Config(
            app, lifespan='off', timeout_keep_alive=HTTP_KEEP_ALIVE_SECONDS, log_level='warning', access_log=False
        )
    )
    worker_container = Container(settings)
    worker = build_worker(worker_container, max_jobs=scenario.worker_slots)
    with socket() as listener:
        listener.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{listener.getsockname()[1]}'
        serving = asyncio.create_task(api.serve(sockets=[listener]))
        consuming = asyncio.create_task(worker.async_run())
        try:
            while not api.started:
                if serving.done():
                    await serving
                    pytest.fail('HTTP server terminated during startup')
                await asyncio.sleep(0.02)
            async with AsyncExitStack() as stack:
                await _exercise(stack, url, assistant_load_provider, scenario)
        finally:
            api.should_exit = True
            try:
                await worker.close()
                with suppress(asyncio.CancelledError):
                    await consuming
            finally:
                try:
                    await serving
                finally:
                    await worker_container.close()
