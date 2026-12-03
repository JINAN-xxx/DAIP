"""Exercise MCP access and workspace retirement against a local endpoint."""

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from tests.core.integration.test_platform_module_permissions import grant, member
from tests.core.integration.test_work_agent_execution import consume, workspace_model
from tests.core.integration.test_work_agent_execution import workspace_provider as workspace_provider  # noqa: PLC0414
from tests.core.integration.test_workspace_search import create_task
from tests.core.permission_support import account, grants
from tests.core.workspace_provider import WorkspaceProvider
from zhiheng.runtime.orm import Run

TOKEN = 'fixture-mcp-secret'
QUERY = {'query': '办公制度'}


class McpHandler(BaseHTTPRequestHandler):
    def log_message(self, format_string: str, *args: object) -> None:
        pass

    def do_DELETE(self) -> None:
        assert self.headers['MCP-Session-Id'] == 'sample-session'
        self.send_response(204)
        self.end_headers()

    def do_POST(self) -> None:
        assert self.headers['Authorization'] == f'Bearer {TOKEN}'
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        name = request['method']
        if name != 'initialize':
            assert self.headers['MCP-Session-Id'] == 'sample-session'
            assert self.headers['MCP-Protocol-Version'] == '2025-06-18'
        if name == 'notifications/initialized':
            self.send_response(202)
            self.end_headers()
            return
        rejected = {
            'initialize': self.server.initialize_error,
            'tools/list': self.server.list_error,
        }.get(name)
        if rejected:
            self.send_response(rejected)
            self.end_headers()
            return
        if name == 'initialize':
            result = {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}}}
        elif name == 'tools/list':
            result = {
                'tools': [
                    {
                        'name': 'policy_lookup',
                        'description': self.server.description,
                        'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}}},
                        **(
                            {'annotations': {'readOnlyHint': self.server.read_only_hint}}
                            if self.server.read_only_hint is not None
                            else {}
                        ),
                    }
                ]
            }
        else:
            assert name == 'tools/call'
            self.server.calls.append(request['params'])
            result = self.server.result
        body = json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}).encode()
        self.send_response(200)
        if name == 'initialize':
            self.send_header('MCP-Session-Id', 'sample-session')
        sse = name == 'tools/call'
        self.send_header('Content-Type', 'text/event-stream' if sse else 'application/json')
        self.end_headers()
        self.wfile.write(b'data: ' + body + b'\n\n' if sse else body)


class TestServer(ThreadingHTTPServer):
    __test__ = False
    daemon_threads = True
    description = '查询已公开的制度'
    read_only_hint: bool | None = True
    initialize_error: int | None = None
    list_error: int | None = None
    result = {'content': [{'type': 'text', 'text': f'制度查询结果 {TOKEN}'}]}

    def __init__(self) -> None:
        super().__init__(('127.0.0.1', 0), McpHandler)
        self.calls: list[dict[str, object]] = []


@contextmanager
def running_mcp_endpoint() -> Iterator[TestServer]:
    server = TestServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def mcp_endpoint() -> Iterator[TestServer]:
    with running_mcp_endpoint() as server:
        yield server


async def register_endpoint(admin: httpx.AsyncClient, app: FastAPI, mcp_endpoint: TestServer) -> tuple[str, str]:
    endpoint = f'http://127.0.0.1:{mcp_endpoint.server_port}/mcp'
    registered = {'name': '制度服务', 'endpoint': endpoint}
    response = await admin.post('/api/mcp/servers', json=registered)
    assert response.status_code == 403, response.text
    mcp = app.state.container.mcp
    mcp.transport.allowed_endpoints |= {endpoint}
    response = await admin.post('/api/mcp/servers', json={**registered, 'token': TOKEN})
    assert response.status_code == 201, response.text
    server = response.json()
    path = f'/api/mcp/servers/{server["id"]}'
    assert server['has_token'] and TOKEN not in response.text
    response = await admin.post(path + '/sync', json={'expected_version': server['version']})
    assert response.status_code == 200, response.text
    server = response.json()
    assert server['tools'][0]['enabled'] is False and mcp_endpoint.calls == []
    response = await admin.get('/api/mcp/roles')
    assert response.status_code == 200, response.text
    role_ids = [role['id'] for role in response.json()]
    assert role_ids
    response = await admin.put(
        path + '/tools/policy_lookup',
        json={'enabled': True, 'role_ids': role_ids, 'expected_version': server['version']},
    )
    assert response.status_code == 200, response.text
    response = await admin.patch(
        path, json={**registered, 'enabled': True, 'expected_version': response.json()['version']}
    )
    assert response.status_code == 200, response.text
    return path, server['id']


async def test_mcp_console_works_with_no_servers_configured(admin: httpx.AsyncClient, app: FastAPI) -> None:
    assert app.state.container.mcp.transport.allowed_endpoints == frozenset()
    for path in ('/api/mcp/tools', '/api/mcp/servers'):
        response = await admin.get(path)
        assert response.status_code == 200, response.text
        assert response.json() == []


@pytest.mark.parametrize(
    ('stage', 'http_status', 'message', 'error_code'),
    [
        ('initialize_error', 503, '连接失败', 'mcp_unreachable'),
        ('initialize_error', 401, 'Bearer Token', 'mcp_auth_failed'),
        ('initialize_error', 404, 'Streamable HTTP', 'mcp_endpoint_not_found'),
        ('list_error', 503, '读取 MCP 工具清单失败', 'mcp_unreachable'),
    ],
)
async def test_mcp_connection_failure_preserves_registered_service(
    admin: httpx.AsyncClient,
    app: FastAPI,
    mcp_endpoint: TestServer,
    stage: str,
    http_status: int,
    message: str,
    error_code: str,
) -> None:
    path, _ = await register_endpoint(admin, app, mcp_endpoint)
    before = (await admin.get('/api/mcp/servers')).json()
    setattr(mcp_endpoint, stage, http_status)
    response = await admin.get(path + '/connection')
    assert response.status_code == 200, response.text
    connection = response.json()
    assert connection['connected'] is False and connection['version'] == before[0]['version']
    assert connection['checked_at'] and message in connection['message']
    failed_sync = await admin.post(path + '/sync', json={'expected_version': before[0]['version']})
    assert failed_sync.status_code == 502 and failed_sync.json()['error']['code'] == error_code, failed_sync.text
    assert TOKEN not in response.text and mcp_endpoint.calls == []
    assert (await admin.get('/api/mcp/servers')).json() == [{**before[0], 'connected': False}]
    catalog = (await admin.get('/api/mcp/tools')).json()
    assert len(catalog) == 1 and catalog[0]['connected'] is False

    setattr(mcp_endpoint, stage, None)
    assert (await admin.get(path + '/connection')).json()['connected'] is True
    catalog = (await admin.get('/api/mcp/tools')).json()
    assert catalog[0]['connected'] is True


@pytest.mark.parametrize('operation', ['configure', 'grant', 'audit'])
async def test_mcp_management_roles_have_independent_rights(
    admin: httpx.AsyncClient, app: FastAPI, mcp_endpoint: TestServer, operation: str
) -> None:
    path, server_id = await register_endpoint(admin, app, mcp_endpoint)
    endpoint = f'http://127.0.0.1:{mcp_endpoint.server_port}/mcp'
    async with account(admin, app, *grants('platform:mcp', operation)) as (client, role, _):
        response = await client.get('/api/mcp/servers')
        assert response.status_code == 200, response.text
        server = response.json()[0]
        assert server['id'] == server_id
        assert server['endpoint'] == (endpoint if operation == 'configure' else None)
        assert server['has_token'] == (True if operation == 'configure' else None)
        assert TOKEN not in response.text
        assert (await client.get('/api/mcp/tools')).json() == []
        if operation == 'configure':
            assert server['tools'][0]['role_ids'] == []
        elif operation == 'grant':
            assert server['tools'][0]['role_ids']
        else:
            assert server['tools'] == []
        probe = await client.get(path + '/connection')
        assert probe.status_code == (200 if operation == 'configure' else 403), probe.text
        if operation == 'configure':
            assert probe.headers['Cache-Control'] == 'no-store'
            assert probe.json()['connected'] is True and probe.json()['version'] == server['version']
        assert (await client.get(path + '/calls')).status_code == (200 if operation == 'audit' else 403)
        assert (await client.get('/api/mcp/roles')).status_code == (200 if operation == 'grant' else 403)
        response = await client.post(path + '/sync', json={'expected_version': server['version']})
        assert response.status_code == (200 if operation == 'configure' else 403), response.text
        if operation == 'configure':
            server = response.json()
            assert server['tools'][0]['role_ids'] == []
        response = await client.put(
            path + '/tools/policy_lookup',
            json={'enabled': True, 'role_ids': [role['id']], 'expected_version': server['version']},
        )
        assert response.status_code == (200 if operation == 'grant' else 403), response.text
        if operation == 'grant':
            server = response.json()
            assert server['endpoint'] is None and server['has_token'] is None
            assert server['tools'][0]['role_ids'] == [role['id']]
        response = await client.patch(
            path,
            json={'name': '制度服务', 'endpoint': endpoint, 'enabled': True, 'expected_version': server['version']},
        )
        assert response.status_code == (200 if operation == 'configure' else 403), response.text
        response = await client.post('/api/mcp/servers', json={'name': '另一个服务', 'endpoint': endpoint})
        assert response.status_code == (201 if operation == 'configure' else 403), response.text


async def test_member_sees_background_connection_status_without_management_access(
    admin: httpx.AsyncClient, app: FastAPI, mcp_endpoint: TestServer
) -> None:
    await grant(app, *grants('platform:mcp', 'use'))
    path, _ = await register_endpoint(admin, app, mcp_endpoint)
    mcp = app.state.container.mcp
    mcp_endpoint.list_error = 503
    await mcp.refresh_connections()
    async with member(app) as client:
        assert (await client.get(path + '/connection')).status_code == 403
        response = await client.get('/api/mcp/tools')
        assert response.status_code == 200, response.text
        (tool,) = response.json()
        assert tool['name'] == 'policy_lookup' and tool['connected'] is False
        assert 'endpoint' not in tool and 'message' not in tool and TOKEN not in response.text

        mcp_endpoint.list_error = None
        await mcp.refresh_connections()
        assert (await client.get('/api/mcp/tools')).json()[0]['connected'] is False
        await mcp.connection_status.redis.delete(f'{mcp.connection_status.namespace}:mcp:connection:refresh')
        await mcp.refresh_connections()
        assert (await client.get('/api/mcp/tools')).json()[0]['connected'] is True
    assert not mcp_endpoint.calls


async def test_workspace_rejects_mcp_selection_and_ignores_legacy_payload(
    admin: httpx.AsyncClient,
    app: FastAPI,
    workspace_provider: WorkspaceProvider,
    mcp_endpoint: TestServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await grant(app, *grants('platform:work', 'use', 'create'), *grants('platform:mcp', 'use'))
    path, server_id = await register_endpoint(admin, app, mcp_endpoint)
    model = await workspace_model(admin, workspace_provider, 'workspace-no-mcp')

    def reply(body: dict[str, object]) -> dict[str, object]:
        assert 'query_mcp' not in json.dumps(body.get('tools', []))
        return {'role': 'assistant', 'content': '工作空间正常返回。'}

    monkeypatch.setattr(workspace_provider, 'response', reply)
    async with member(app) as client:
        assert (await client.get('/api/mcp/servers')).status_code == 403
        tools = (await client.get('/api/mcp/tools')).json()
        assert [tool['name'] for tool in tools] == ['policy_lookup']
        task = await create_task(client, model)
        run_path = f'/api/work/tasks/{task["id"]}/runs'
        selection = {
            'server_id': server_id,
            'name': 'policy_lookup',
            'version': tools[0]['version'],
            'arguments': QUERY,
        }
        body = {'client_request_id': str(uuid4()), 'expected_version': task['version'], 'message': '总结本轮任务'}
        denied = await client.post(run_path, json={**body, 'mcp_tool': selection})
        assert denied.status_code == 422, denied.text
        admitted = await client.post(run_path, json=body)
        assert admitted.status_code == 202, admitted.text
        run_id = UUID(admitted.json()['id'])
        async with app.state.container.database.sessions.begin() as session:
            run = await session.get(Run, run_id)
            assert run is not None and 'mcp_tool' not in run.payload
            run.payload = {**run.payload, 'mcp_tool': {**selection, 'request_id': body['client_request_id']}}
        await consume(app)
        final = (await client.get(run_path + '/' + admitted.json()['id'])).json()
        assert final['status'] == 'completed', final
        assert final['text'] == '工作空间正常返回。'
        assert mcp_endpoint.calls == []
    assert (await admin.get(path + '/calls')).json() == []
