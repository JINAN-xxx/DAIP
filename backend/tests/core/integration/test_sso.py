"""Isolated PostgreSQL/Redis and real HTTP routes, with the V5 provider replaced at the transport boundary."""

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
from sqlalchemy import select

from daip.modules.identity.idm_source import Directory, parse_directory
from daip.modules.identity.orm import IdentityUser
from daip.modules.identity.sso_orm import SsoPolicy
from daip.modules.identity.sso_protocol import CALLBACK, SsoConfig

PASSWORD = 'Quartz7!RiverTide'
SITE = 'https://daip.example'
SSO = '/api/admin/sso'


def configure(app: Any) -> Any:
    container = app.state.container
    config = SsoConfig(
        siam='https://id.example/siam',
        origin=SITE,
        idm='https://id.example/sim',
        client_id='test-app',
        secret='mock-only-key',
    )
    container.siam.config = container.sso.config = container.directory_sync.config = config
    container.settings.cookie_secure = True
    return container


def batch(*, active: str = '1', department: str = 'B', dept_active: str = '1') -> Directory:
    data = [
        {
            'success': 'true',
            'orgs': [
                {'orgId': 'B', 'orgName': '研发部', 'orgParentId': 'A', 'orgStatus': dept_active, 'orgOrder': '20'},
                {'orgId': 'A', 'orgName': '集团', 'orgStatus': '1', 'orgOrder': '10'},
            ],
        },
        {
            'success': True,
            'users': [
                {'userId': '0009', 'userCn': '测试主管', 'userOrgId': 'A', 'userStatus': '1', 'userOrder': '19'},
                {
                    'userId': '0007',
                    'userCn': '测试员工',
                    'userOrgId': department,
                    'userStatus': active,
                    'userOrder': '2',
                    'userInitPasswd': 'discard',
                },
            ],
        },
    ]
    return parse_directory(json.dumps(data).encode())


async def sync(admin: httpx.AsyncClient, container: Any, data: Directory) -> None:
    container.directory_sync.fetch = AsyncMock(return_value=data)
    assert (await admin.post(SSO + '/sync', json={})).status_code == 202
    assert (await admin.post(SSO + '/sync', json={})).status_code == 409
    await asyncio.gather(*(container.directory_sync.tick() for _ in range(4)))
    container.directory_sync.fetch.assert_awaited_once_with(container.siam.config, '')


async def change(admin: httpx.AsyncClient, mode: str, version: int) -> httpx.Response:
    return await admin.put(SSO, json={'mode': mode, 'auto_sync': False, 'expected_version': version})


async def bind(admin: httpx.AsyncClient, uid: str, username: str, *, allow: bool = False) -> httpx.Response:
    users = (await admin.get('/api/admin/users')).json()['items']
    match = next(u for u in users if u['username'] == username)
    return await admin.put(
        SSO + '/binding', json={'uid': uid, 'user_id': match['id'], 'expected_version': 1, 'allow_password': allow}
    )


def mock_oauth(container: Any, uid: str) -> list[str]:
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        assert request.url.host == 'id.example'
        params = request.url.params
        if request.url.path == '/siam/oauth2.0/accessToken':
            assert params['code'] == 'provider-code' and params['client_secret'] == 'mock-only-key'
            assert params['redirect_uri'] == SITE + CALLBACK
            return httpx.Response(200, text='access_token=one-use-test-token&expires=7192')
        assert request.url.path == '/siam/oauth2.0/profile'
        assert params['access_token'] == 'one-use-test-token'
        return httpx.Response(200, json={'id': 'other', 'attributes': [{'mobile': '123'}, {'uid': uid}]})

    container.siam.transport = lambda: httpx.MockTransport(handle)
    return requests


async def start(browser: httpx.AsyncClient) -> dict[str, str]:
    response = await browser.get('/api/auth/sso/start', params={'redirect': '/profile?tab=info#name'})
    assert response.status_code == 303
    assert 'HttpOnly' in response.headers['set-cookie'] and 'Secure' in response.headers['set-cookie']
    url = urlsplit(response.headers['location'])
    assert url.netloc == 'id.example' and url.path == '/siam/oauth2.0/authorize'
    query = parse_qs(url.query)
    assert 'client_secret' not in query and query['redirect_uri'] == [SITE + CALLBACK]
    return {'state': query['state'][0], 'code': 'provider-code'}


async def test_defaults_and_admin_only(admin: httpx.AsyncClient, app: Any) -> None:
    assert (await admin.get('/api/auth/sso/options')).json() == {'mode': 'local'}
    assert (await admin.get('/api/auth/sso/start')).headers['location'].startswith('/login?')
    assert (await change(admin, 'mixed', 1)).status_code == 409
    assert (await admin.post(SSO + '/sync', json={})).status_code == 409
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE) as member:
        assert (
            await member.post('/api/auth/login', json={'username': 'member', 'password': PASSWORD})
        ).status_code == 200
        for method, endpoint in [
            ('GET', ''),
            ('GET', '/employees'),
            ('PUT', ''),
            ('POST', '/sync'),
            ('PUT', '/binding'),
        ]:
            response = await member.request(method, SSO + endpoint, json={})
            assert response.status_code == 403


async def test_directory_binding_login_logout_and_disabled_user(admin: httpx.AsyncClient, app: Any) -> None:
    c = configure(app)
    await sync(admin, c, batch())
    overview = await admin.get(SSO)
    assert overview.json()['history'][0]['people'] == 2
    assert 'mock-only-key' not in overview.text
    directory = await admin.get(SSO + '/employees')
    assert 'discard' not in directory.text
    assert [r['uid'] for r in directory.json()['items']] == ['0007', '0009']
    assert (await admin.get(SSO + '/employees', params={'search': '研发部'})).json()['total'] == 1
    assert (await bind(admin, '0007', 'member')).status_code == 204
    assert (await bind(admin, '0009', 'member')).status_code == 409
    assert (await change(admin, 'mixed', 1)).status_code == 204
    assert (await change(admin, 'local', 1)).status_code == 409
    assert (await change(admin, 'sso', 2)).status_code == 409
    async with c.database.sessions() as db:
        identifier = str(await db.scalar(select(IdentityUser.id).where(IdentityUser.username == 'member')))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE) as browser:
        login = {'username': 'member', 'password': PASSWORD}
        assert (await browser.post('/api/auth/login', json=login)).status_code == 403
        calls = mock_oauth(c, '0007')
        params = await start(browser)
        cookie = browser.cookies.get('daip_sso_flow')
        ok = await browser.get(CALLBACK, params=params)
        assert ok.headers['location'] == '/profile?tab=info#name'
        assert 'no-store' in ok.headers['cache-control']
        user = (await browser.get('/api/auth/me')).json()
        assert user['id'] == identifier and user['display_name'] == '测试员工' and not user['is_admin']
        profile = (await browser.get('/api/auth/profile')).json()
        assert profile['department_name'] == '研发部' and profile['directory_managed']
        changed = await browser.patch(
            '/api/auth/profile', json={'display_name': '临时名', 'expected_version': profile['version']}
        )
        assert changed.status_code == 409 and changed.json()['error']['code'] == 'idm_managed'
        result = await browser.post('/api/auth/logout', json={})
        assert result.status_code == 204 and result.headers['x-daip-logout'].startswith(
            'https://id.example/siam/logout?'
        )
        assert (await browser.get('/api/auth/me')).status_code == 401
        browser.cookies.set('daip_sso_flow', cookie, path=CALLBACK, domain='daip.example')
        assert (await browser.get(CALLBACK, params=params)).headers['location'].startswith('/login?')
        assert len(calls) == 2
        assert (await browser.get(CALLBACK, params=await start(browser))).headers['location'].startswith('/profile')
        await sync(admin, c, batch(dept_active='0'))
        assert (await browser.get('/api/auth/me')).status_code == 200
        await sync(admin, c, batch(department='A'))
        assert (await browser.get('/api/auth/profile')).json()['department_name'] == '集团'
        await sync(admin, c, batch(active='0'))
        assert (await browser.get('/api/auth/me')).status_code == 401
        assert (await browser.get(CALLBACK, params=await start(browser))).headers['location'].startswith('/login?')
        assert (await browser.post('/api/auth/login', json=login)).status_code == 401
        assert (await change(admin, 'local', 2)).status_code == 204
        assert (await browser.post('/api/auth/login', json=login)).status_code == 401


async def test_invalid_batch_rolls_back_and_retry_preserves_cursor(admin: httpx.AsyncClient, app: Any) -> None:
    c = configure(app)
    await sync(admin, c, batch())
    async with c.database.sessions() as db:
        cursor = await db.scalar(select(SsoPolicy.cursor_at))
    await sync(admin, c, batch(department='does-not-exist', dept_active='0'))
    assert '缺失' in (await admin.get(SSO)).json()['history'][0]['error']
    async with c.database.sessions() as db:
        assert await db.scalar(select(SsoPolicy.cursor_at)) == cursor
    assert all(r['is_active'] for r in (await admin.get('/api/admin/departments')).json()['items'])
    await sync(admin, c, batch())
    assert (await admin.get(SSO)).json()['history'][0]['error'] is None


async def test_binding_is_explicit_and_reversible(admin: httpx.AsyncClient, app: Any) -> None:
    c = configure(app)
    await sync(admin, c, batch())
    assert (await change(admin, 'mixed', 1)).status_code == 204
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE) as browser:
        mock_oauth(c, '0007')
        result = await browser.get(CALLBACK, params=await start(browser))
        assert '尚未绑定' in parse_qs(urlsplit(result.headers['location']).query)['reason'][0]
        assert (await browser.get('/api/auth/me')).status_code == 401
        assert (await bind(admin, '0007', 'member')).status_code == 204
        assert (await browser.get(CALLBACK, params=await start(browser))).headers['location'].startswith('/profile')
        employee = (await admin.get(SSO + '/employees', params={'search': 'member'})).json()['items'][0]
        assert (
            await admin.put(
                SSO + '/binding',
                json={'uid': employee['uid'], 'user_id': None, 'expected_version': employee['version']},
            )
        ).status_code == 204
        assert (await browser.get('/api/auth/me')).status_code == 401
        assert (
            await browser.post('/api/auth/login', json={'username': 'member', 'password': PASSWORD})
        ).status_code == 200
        assert (await browser.get('/api/auth/me')).json()['id'] == employee['user_id']


async def test_mixed_local_exemption_then_sso_only(admin: httpx.AsyncClient, app: Any) -> None:
    c = configure(app)
    await sync(admin, c, batch())
    assert (await change(admin, 'mixed', 1)).status_code == 204
    assert (await bind(admin, '0007', 'member', allow=True)).status_code == 204
    assert (await bind(admin, '0009', 'admin', allow=True)).status_code == 204
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE) as browser:
        login = {'username': 'member', 'password': PASSWORD}
        assert (await browser.post('/api/auth/login', json=login)).status_code == 200
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE) as manager:
            mock_oauth(c, '0009')
            assert (await manager.get(CALLBACK, params=await start(manager))).headers['location'].startswith('/profile')
            assert (await change(manager, 'sso', 2)).status_code == 204
            assert (await browser.get('/api/auth/me')).status_code == 401
            assert (await browser.post('/api/auth/login', json=login)).status_code == 403
            assert (await manager.get(SSO)).status_code == 200
            assert (await change(manager, 'local', 3)).status_code == 204
            assert (await manager.get('/api/auth/me')).status_code == 401
            assert (await browser.post('/api/auth/login', json=login)).status_code == 200
