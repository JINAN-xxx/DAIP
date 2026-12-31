"""Original developer UI with controlled new-core HTTP boundaries."""

from browser_clipboard import read_clipboard
import asyncio
import contextlib
import json
import os
from pathlib import Path
import re
import unittest
from urllib.parse import parse_qs, urlparse

from playwright.async_api import async_playwright, expect


class ChatHistoryInteractions:
    async def open_history(self):
        await self.page.locator('.chat-toolbar').get_by_role('button', name='历史记录', exact=True).click()
        dialog = self.page.get_by_role('dialog', name='历史记录', exact=True)
        await expect(dialog).to_be_visible()
        # Ant Modal moves keyboard focus after its opening animation.
        await expect(dialog.locator(':focus')).to_have_count(1)
        return dialog

    async def close_history(self):
        dialog = self.page.get_by_role('dialog', name='历史记录', exact=True)
        await dialog.get_by_role('button', name='Close', exact=True).click()
        await expect(dialog).to_be_hidden()

    async def select_conversation(self, title):
        dialog = await self.open_history()
        await dialog.get_by_role('button', name=title, exact=True).click()
        await expect(dialog).to_be_hidden()


class DeveloperBoundary(ChatHistoryInteractions, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(headless=True)
        self.context = await self.browser.new_context(viewport={'width': 1440, 'height': 900}, permissions=['clipboard-read', 'clipboard-write'])
        self.page = await self.context.new_page()
        self.page.set_default_timeout(10000)
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.origin = os.environ.get('PLATFORM_BROWSER_URL', 'http://127.0.0.1:15194')
        self.app = {'id': 'app-1', 'code': 'internal-tools', 'name': '内部工具', 'status': 'active', 'version': 1, 'owner_id': 'user-1', 'created_at': '2026-10-23T00:00:00Z', 'updated_at': '2026-10-23T00:00:00Z', 'deleted_at': None, 'source_file_limit': 1000, 'source_byte_limit': 1073741824}
        self.keys = []
        self.key_pages = []
        self.posts = []
        self.secret = 'sk-zh_fixture-only-one-time-secret'
        self.hold_keys = False
        self.keys_requested = asyncio.Event()
        self.release_keys = asyncio.Event()
        await self.page.route(self.origin + '/api/**', self.respond)

    async def asyncTearDown(self):
        self.release_keys.set()
        await self.context.close()
        await self.browser.close()
        await self.playwright.stop()
        self.assertEqual(self.errors, [])

    async def respond(self, route):
        path = urlparse(route.request.url).path
        method = route.request.method
        status = 200
        if path in ('/api/developer/openapi/resources-v1.json', '/api/developer/openapi/inference-v1.json'):
            # The fixture server only serves the exported schemas, never a live API.
            return await route.continue_(url=self.origin + path.removeprefix('/api/developer'))
        if path == '/api/auth/me':
            body = {'id': 'user-1', 'username': 'admin', 'is_admin': True}
        elif path == '/api/developer/applications/scope-catalog':
            values = [('models:invoke', '模型调用', True), ('agents:invoke', '智能体调用', False), ('files:read', '读取文件', False), ('files:write', '管理文件', False), ('knowledge:query', '知识检索', False), ('knowledge:write', '管理知识库', False)]
            body = json.loads(Path(os.environ['PLATFORM_SCOPE_FIXTURE']).read_text()) if os.environ.get('PLATFORM_SCOPE_FIXTURE') else {'scopes': [item[0] for item in values], 'definitions': [{'scope': scope, 'label': label, 'description': label, 'requires_models': required, 'grantable': True, 'reason': None} for scope, label, required in values], 'caps': {'resource_rpm_min': 1, 'resource_rpm_max': 120}}
        elif path == '/api/models/connection-options':
            body = [{'id': 'connection-1', 'name': '团队服务', 'enabled': True}]
        elif path == '/api/models':
            body = [{'id': 'model-1', 'name': '日常助手', 'connection_id': 'connection-1', 'upstream_model': 'upstream-private', 'max_output_tokens': 512, 'model_type': 'chat', 'published': True, 'enabled': True, 'capabilities': ['chat', 'stream']}]
        elif path == '/api/chat/conversations':
            body = []
        elif path == '/api/knowledge/available':
            body = []
        elif path == '/api/developer/applications':
            if method == 'POST':
                payload = route.request.post_data_json
                self.posts.append(payload)
                self.app.update(payload)
                status = 201
                body = self.app
            else:
                items = [self.app] if self.app['deleted_at'] is None else []
                body = {'items': items, 'total': len(items), 'page': 1, 'page_size': 10}
        elif path == '/api/developer/applications/app-1':
            if method == 'PATCH':
                payload = route.request.post_data_json
                self.posts.append(payload)
                self.app['name'] = payload['name']
                self.app['version'] += 1
            elif method == 'DELETE':
                self.app['deleted_at'] = '2026-10-23T01:00:00Z'
            body = self.app
        elif path == '/api/developer/applications/app-1/agent-candidates':
            body = {'items': [{'id': 'agent-1', 'name': '研究助手'}]}
        elif path == '/api/developer/applications/app-1/resource-access':
            body = {'application_version': 1, 'source_count': 1, 'source_bytes': 8,
                    'source_file_limit': 20, 'source_byte_limit': 1024, 'can_bind_resources': True,
                    'can_configure_quota': True, 'items': [{'kind':'file', 'resource_id':'file-1',
                    'display_name':'示例文件', 'status':'active', 'owned':True, 'available':True,
                    'allowed_actions':['read','write'], 'actions':['read']}]}
        elif path.endswith('/app-1/disable') or path.endswith('/app-1/enable'):
            self.app['status'] = 'disabled' if path.endswith('/disable') else 'active'
            self.app['version'] += 1
            body = self.app
        elif path == '/api/developer/applications/app-1/keys':
            if method == 'POST':
                payload = route.request.post_data_json
                self.posts.append(payload)
                key = {'id': 'key-1', 'application_id': 'app-1', 'name': payload['name'], 'prefix': 'sk-zh_fixture…', 'status': 'active', 'model_ids': payload['model_ids'], 'scopes': payload.get('scopes', ['models:invoke', 'agents:invoke']), 'resource_rpm_limit': payload.get('resource_rpm_limit', 120), 'rpm_limit': payload.get('rpm_limit'), 'tpm_limit': payload.get('tpm_limit'), 'concurrency_limit': payload.get('concurrency_limit'), 'monthly_budget': None, 'currency': 'USD', 'created_at': '2026-10-23T00:00:00Z', 'expires_at': None, 'retire_at': None, 'last_used_at': None}
                self.keys.append(key)
                for field in ('agent_ids', 'resource_grants', 'create_resource_kinds'):
                    if field in payload: key[field] = payload[field]
                body = {**key, 'api_key': self.secret}
                status = 201
            else:
                if self.hold_keys:
                    self.keys_requested.set()
                    await self.release_keys.wait()
                query = parse_qs(urlparse(route.request.url).query)
                page = int(query.get('page', ['1'])[0])
                page_size = int(query.get('page_size', ['20'])[0])
                self.key_pages.append(page)
                offset = (page - 1) * page_size
                body = {'items': self.keys[offset:offset + page_size], 'total': len(self.keys), 'page': page, 'page_size': page_size}
        elif path == '/api/developer/applications/app-1/usage':
            body = {'items': [{'id': 'usage-1', 'run_id': 'run-1', 'application_id': 'app-1', 'key_id': 'key-1', 'model_id': 'model-1', 'operation': 'chat', 'status': 'unknown', 'run_status': 'completed', 'error': None, 'input_tokens': None, 'output_tokens': None, 'search_units': None, 'billable_cost': None, 'currency': 'USD', 'rate_card_id': None, 'rate_version': None, 'created_at': '2026-10-23T00:00:00Z'}], 'total': 1, 'page': 1, 'page_size': 10}
        else:
            body = {'error': {'code': 'fixture_missing', 'message': path}}
            status = 404
        for key in self.keys:
            key.setdefault('scopes', ['models:invoke', 'agents:invoke'])
            key.setdefault('resource_rpm_limit', 120)
            key.setdefault('agent_ids', [])
            key.setdefault('resource_grants', [])
            key.setdefault('create_resource_kinds', [])
        await route.fulfill(status=status, content_type='application/json', body=json.dumps(body))

    async def open_details(self):
        await self.page.goto(self.origin + '/developer?applicationId=app-1&tab=overview')
        await expect(self.page.get_by_role('heading', name=self.app['name'], exact=True)).to_be_visible()
        await expect(self.page.get_by_role('heading', name='内部工具', exact=True)).to_be_visible()

    async def choose_key_target(self, dialog, field, label):
        select = dialog.locator(f'.ant-select[aria-label="{field}"]')
        await select.locator('.ant-select-selector').click()
        menu = self.page.locator('.ant-select-dropdown:visible')
        await menu.locator('.ant-select-item-option-content').get_by_text(label, exact=True).click()
        await expect(select.get_by_role('combobox')).to_have_attribute('aria-expanded', 'false')
        await expect(menu).to_be_hidden()
        await dialog.get_by_label('密钥名称', exact=True).click()


class DeveloperUIRegressions(DeveloperBoundary):
    async def test_detail_tabs_reuse_loaded_data_and_refresh_on_request(self):
        app_path = '/api/developer/applications/app-1'
        reads = []
        self.page.on('request', lambda request: reads.append(urlparse(request.url).path))
        await self.page.route(
            '**' + app_path + '/usage?*',
            lambda route: route.fulfill(json={'items': [], 'total': 0}),
        )
        await self.page.route(
            '**' + app_path + '/request-logs?*',
            lambda route: route.fulfill(json={'items': [], 'total': 0}),
        )
        await self.open_details()
        overview = self.page.get_by_role('tab', name='概览', exact=True)
        tabs = [
            ('访问密钥', '暂无访问密钥', '/keys'),
            ('资源授权', '示例文件', '/resource-access'),
            ('调用记录', '暂无调用记录', '/usage'),
            ('请求诊断', '暂无请求诊断', '/request-logs'),
        ]
        for label, text, suffix in tabs:
            self.assertNotIn(app_path + suffix, reads)
            tab = self.page.get_by_role('tab', name=label, exact=True)
            await tab.click()
            await expect(self.page.get_by_text(text, exact=True)).to_be_visible()
            await overview.click()
            await tab.click()
            await expect(self.page.get_by_text(text, exact=True)).to_be_visible()
            self.assertEqual(reads.count(app_path + suffix), 1)
        self.assertEqual(reads.count(app_path), 1)
        self.assertEqual(reads.count(app_path + '/keys'), 1)
        self.assertNotIn('/api/models', reads)
        async with self.page.expect_response('**' + app_path + '/request-logs?*'):
            await self.page.get_by_role('button', name='刷新请求记录', exact=True).click()
        self.assertEqual(reads.count(app_path + '/request-logs'), 2)

    async def test_return_to_overview_while_keys_are_loading(self):
        self.hold_keys = True
        await self.open_details()
        keys = self.page.get_by_role('tab', name='访问密钥', exact=True)
        await keys.click()
        await asyncio.wait_for(self.keys_requested.wait(), 10)
        await self.page.get_by_role('tab', name='概览', exact=True).click()
        await expect(self.page.get_by_role('button', name='前往访问密钥')).to_be_visible()
        await keys.click()
        self.release_keys.set()
        await expect(self.page.get_by_text('暂无访问密钥', exact=True)).to_be_visible()
        self.assertEqual(self.key_pages, [1])

    async def test_request_log_shows_upstream_limits_separately(self):
        cases = [
            ('rate_limit_exceeded', 429, '平台请求达到限额'),
            ('provider_rate_limited', 429, '模型服务商限制请求'),
            ('provider_insufficient_balance', 502, '模型服务商欠费或余额不足'),
            ('provider_quota_exhausted', 502, '模型服务商额度已用尽'),
        ]
        items = [
            {'id': f'limit-{i}', 'method': 'POST', 'route': '/v1/chat/completions',
             'status': status, 'error_code': code, 'created_at': '2026-10-23T00:00:00Z'}
            for i, (code, status, _) in enumerate(cases)
        ]
        await self.page.route('**/api/developer/applications/app-1/request-logs?*',
                              lambda route: route.fulfill(json={'items': items, 'total': len(items)}))
        await self.open_details()
        await self.page.get_by_role('tab', name='请求诊断', exact=True).click()
        for code, _, label in cases:
            row = self.page.get_by_role('row').filter(has_text=code)
            await expect(row).to_contain_text(label)

    async def test_request_log_refresh_failure_preserves_existing_rows(self):
        loaded = False

        async def logs(route):
            nonlocal loaded
            if loaded:
                return await route.fulfill(status=503, json={
                    'error': {'code': 'unavailable', 'message': '请求诊断暂不可用'}
                })
            loaded = True
            return await route.fulfill(json={'items': [{
                'id': 'request-1', 'method': 'POST', 'route': '/v1/mcp',
                'status': 200, 'error_code': None, 'created_at': '2026-10-23T00:00:00Z',
            }], 'total': 1})

        await self.page.route('**/api/developer/applications/app-1/request-logs?*', logs)
        await self.open_details()
        await self.page.get_by_role('tab', name='请求诊断', exact=True).click()
        row = self.page.get_by_role('row').filter(has_text='request-1')
        await expect(row).to_be_visible()
        await self.page.get_by_role('button', name='刷新请求记录', exact=True).click()
        warning = self.page.get_by_role('alert').filter(has_text='刷新失败，当前列表可能已过期')
        await expect(warning).to_contain_text('请求诊断暂不可用')
        await expect(row).to_be_visible()

    async def test_resource_tab_loads_the_new_applications_data(self):
        app_path = '/api/developer/applications'
        second_app = {**self.app, 'id': 'app-2', 'code': 'team-tools', 'name': '团队工具'}
        await self.page.route(
            '**' + app_path + '?*',
            lambda route: route.fulfill(json={'items': [self.app, second_app], 'total': 2}),
        )
        await self.page.route(
            '**' + app_path + '/app-2',
            lambda route: route.fulfill(json=second_app),
        )
        await self.page.route(
            '**' + app_path + '/app-2/resource-access',
            lambda route: route.fulfill(json={
                'application_version': 1, 'source_count': 0, 'source_bytes': 0,
                'source_file_limit': 10, 'source_byte_limit': 1024,
                'can_bind_resources': True, 'can_configure_quota': True, 'items': [],
            }),
        )
        await self.open_details()
        resources = self.page.get_by_role('tab', name='资源授权', exact=True)
        await resources.click()
        await expect(self.page.get_by_text('示例文件', exact=True)).to_be_visible()
        await self.page.get_by_role('button', name=re.compile('应用列表')).click()
        await self.page.get_by_role('button', name='管理应用“团队工具”', exact=True).click()
        await resources.click()
        await expect(self.page.get_by_text('尚未授权资源', exact=True)).to_be_visible()
        await expect(self.page.get_by_text('示例文件', exact=True)).to_have_count(0)

    async def test_application_search_resets_pagination_and_clear_restores_list(self):
        items = [self.app] + [
            {**self.app, 'id': f'app-{index}', 'code': f'tool-{index}', 'name': f'工具 {index}'}
            for index in range(2, 13)
        ]
        reads = []

        async def applications(route):
            query = parse_qs(urlparse(route.request.url).query)
            page = int(query.get('page', ['1'])[0])
            size = int(query.get('page_size', ['10'])[0])
            search = query.get('search', [''])[0]
            reads.append((page, search))
            matches = [item for item in items if search in item['name'] or search in item['code']]
            await route.fulfill(json={
                'items': matches[(page - 1) * size:page * size],
                'total': len(matches), 'page': page, 'page_size': size,
            })

        await self.page.route('**/api/developer/applications?*', applications)
        await self.page.goto(self.origin + '/developer')
        await expect(self.page.locator('.application-row')).to_have_count(10)
        await expect(self.page.locator('.ant-pagination-options')).to_contain_text('10 条/页')
        await self.page.locator('.ant-pagination-next button').click()
        await expect(self.page.locator('.application-row')).to_have_count(2)
        search = self.page.get_by_role('textbox', name='搜索应用', exact=True)
        await search.fill('internal-tools')
        await search.press('Enter')
        await expect(self.page.locator('.application-row')).to_have_count(1)
        await expect(self.page.locator('.application-total')).to_have_text('共 1 个')
        self.assertEqual(reads[-1], (1, 'internal-tools'))
        await self.page.locator('.application-tools .ant-input-clear-icon').click()
        await expect(self.page.locator('.application-row')).to_have_count(10)
        await expect(self.page.locator('.application-total')).to_have_text('共 12 个')
        self.assertEqual(reads[-1], (1, ''))

    async def test_key_pages_are_loaded_for_list_and_model_grants(self):
        self.keys = [{'id': f'key-{index}', 'application_id': 'app-1', 'name': f'客户端{index}', 'prefix': f'sk-zh_fixture-{index}', 'status': 'active', 'model_ids': ['last-page-model'] if index == 120 else ['model-1'], 'rpm_limit': None, 'tpm_limit': None, 'concurrency_limit': None, 'expires_at': None, 'last_used_at': None} for index in range(121)]
        await self.open_details()
        await self.page.get_by_role('tab', name='访问密钥', exact=True).click()
        await expect(self.page.locator('.key-row')).to_have_count(121)
        self.assertEqual(self.key_pages, [1, 2])
        last_key = self.page.locator('.key-row').filter(has=self.page.get_by_text('客户端120', exact=True))
        await last_key.get_by_text('授权与限额', exact=True).click()
        await expect(last_key.get_by_text('直接调用的模型：last-page-model')).to_be_visible()

    async def delayed_edit_navigation(self, destination):
        hold = False
        requested, release = asyncio.Event(), asyncio.Event()
        original = self.respond
        async def fixtures(route):
            nonlocal hold
            path = urlparse(route.request.url).path
            if path == '/api/developer/applications/app-1' and route.request.method == 'PATCH':
                self.app['name'] = route.request.post_data_json['name']
                self.app['version'] += 1
                hold = True
                await route.fulfill(json=self.app)
            elif path == '/api/developer/applications' and hold:
                requested.set()
                await release.wait()
                with contextlib.suppress(Exception):
                    await route.fulfill(json={'items': [self.app], 'total': 1})
            else:
                await original(route)
        await self.page.unroute(self.origin + '/api/**')
        await self.page.route(self.origin + '/api/**', fixtures)
        try:
            await self.open_details()
            await self.page.get_by_role('button', name=re.compile('编辑')).click()
            dialog = self.page.get_by_role('dialog')
            await dialog.get_by_placeholder('例如内部智能工具').fill('已修改')
            await dialog.get_by_role('button', name=re.compile(r'^保\s*存$')).click()
            await requested.wait()
            await expect(dialog).not_to_be_visible()
            if destination == 'models':
                await self.page.get_by_role('link', name='模型目录', exact=True).click()
                await expect(self.page.get_by_role('heading', name='模型目录', exact=True)).to_be_visible()
            else:
                await self.page.get_by_role('button', name=re.compile('应用列表')).click()
            release.set()
            await self.page.wait_for_timeout(400)
            self.assertNotIn('applicationId=', self.page.url)
        finally:
            release.set()

    async def test_late_save_does_not_modify_another_module_route(self):
        await self.delayed_edit_navigation('models')

    async def test_late_save_does_not_reopen_application_details(self):
        await self.delayed_edit_navigation('list')

    async def test_rotation_response_cannot_reopen_secret_after_tab_change(self):
        key = {'id': 'key-1', 'application_id': 'app-1', 'name': '客户端', 'prefix': 'sk-zh_fixture…', 'status': 'active', 'model_ids': ['model-1'], 'scopes': ['models:invoke', 'agents:invoke'], 'resource_rpm_limit': 120, 'rpm_limit': None, 'tpm_limit': None, 'concurrency_limit': None, 'expires_at': None, 'last_used_at': None}
        self.keys = [key]
        requested, release = asyncio.Event(), asyncio.Event()
        async def rotate(route):
            requested.set()
            await release.wait()
            with contextlib.suppress(Exception):
                await route.fulfill(json={**key, 'id': 'key-2', 'api_key': self.secret})
        await self.page.route(self.origin + '/api/developer/applications/app-1/keys/key-1/rotate', rotate)
        try:
            await self.open_details()
            await self.page.get_by_role('tab', name='访问密钥', exact=True).click()
            await self.page.locator('.key-row').get_by_role('button', name='更多操作', exact=True).click()
            await self.page.get_by_role('menuitem', name='轮换密钥', exact=True).click()
            await self.confirm_action('轮换后旧密钥')
            await requested.wait()
            await self.page.get_by_role('tab', name='调用记录', exact=True).click()
            release.set()
            await self.page.wait_for_timeout(400)
            await expect(self.page.get_by_text(self.secret, exact=True)).to_have_count(0)
        finally:
            release.set()

    async def test_failed_detail_is_visible_and_can_retry(self):
        attempts = 0
        async def detail(route):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                await route.fulfill(status=503, json={'error': {'code': 'unavailable', 'message': '应用服务暂时不可用'}})
            else:
                await route.fulfill(status=200, json=self.app)
        await self.page.route(self.origin + '/api/developer/applications/app-1', detail)
        await self.page.goto(self.origin + '/developer?applicationId=app-1')
        await expect(self.page.get_by_text('应用服务暂时不可用', exact=True)).to_be_visible()
        await self.page.get_by_role('button', name=re.compile(r'^重\s*试$')).click()
        await expect(self.page.get_by_role('heading', name='内部工具', exact=True)).to_be_visible()

    async def test_missing_detail_returns_to_first_available_application(self):
        await self.page.goto(self.origin + '/developer?applicationId=missing')
        await expect(self.page.get_by_role('heading', name='内部工具', exact=True)).to_be_visible()
        await expect(self.page).to_have_url(re.compile(r'applicationId=app-1'))

    async def test_failed_lifecycle_action_preserves_record_and_shows_error(self):
        await self.open_details()
        await self.page.route(self.origin + '/api/developer/applications/app-1/disable', lambda route: route.fulfill(status=409, json={'error': {'code': 'conflict', 'message': '应用状态已变化，请刷新后重试'}}))
        await self.select_application_action('停用')
        await self.confirm_action('停用后，该应用下所有访问密钥将无法调用')
        await expect(self.page.get_by_text('应用状态已变化，请刷新后重试', exact=True)).to_be_visible()
        await expect(self.page.get_by_role('heading', name='内部工具', exact=True)).to_be_visible()

    async def test_old_model_tab_opens_keys_and_preserves_model_reference(self):
        self.keys = [{'id': 'key-1', 'application_id': 'app-1', 'name': '已授权客户端', 'prefix': 'sk-zh_fixture…', 'status': 'active', 'model_ids': ['unavailable-model'], 'rpm_limit': None, 'tpm_limit': None, 'concurrency_limit': None, 'monthly_budget': None, 'currency': 'USD', 'created_at': '2026-10-23T00:00:00Z', 'expires_at': None, 'retire_at': None, 'last_used_at': None}]
        await self.page.goto(self.origin + '/developer?applicationId=app-1&tab=models')
        await expect(self.page.get_by_role('tab', name='模型直调授权', exact=True)).to_have_count(0)
        await expect(self.page.get_by_role('tab', name='访问密钥', exact=True)).to_have_attribute('aria-selected', 'true')
        key = self.page.locator('.key-row').filter(has_text='已授权客户端')
        await key.get_by_text('授权与限额', exact=True).click()
        await expect(key.get_by_text('直接调用的模型：unavailable-model')).to_be_visible()

    async def select_application_action(self, label):
        header = self.page.locator('.application-context-bar')
        await header.get_by_role('button', name='更多操作', exact=True).click()
        await self.page.get_by_role('menuitem', name=label, exact=True).click()

    async def confirm_action(self, text):
        dialog = self.page.get_by_role('dialog').filter(has_text=text)
        await dialog.get_by_role('button', name=re.compile(r'^确\s*定$')).click()

    async def test_application_edit_lifecycle_and_soft_delete(self):
        await self.open_details()
        await self.page.get_by_role('button', name=re.compile('编辑')).click()
        dialog = self.page.get_by_role('dialog')
        await dialog.get_by_placeholder('例如内部智能工具').fill('更新后的应用')
        await dialog.get_by_role('button', name=re.compile(r'^保\s*存$')).click()
        await expect(dialog).not_to_be_visible()
        await expect(self.page.get_by_role('heading', name='更新后的应用', exact=True)).to_be_visible()
        self.assertIn({'name': '更新后的应用', 'expected_version': 1}, self.posts)
        await self.select_application_action('停用')
        await self.confirm_action('停用后，该应用下所有访问密钥将无法调用')
        await self.select_application_action('重新启用')
        await self.confirm_action('重新启用后')
        await self.select_application_action('停用')
        await self.confirm_action('停用后，该应用下所有访问密钥将无法调用')
        await self.select_application_action('删除应用')
        await self.confirm_action('删除后应用将不再显示')
        await expect(self.page.get_by_text('暂无开发者应用', exact=True)).to_be_visible()
        self.assertIsNotNone(self.app['deleted_at'])

    async def test_original_application_create_uses_new_contract(self):
        await self.page.goto(self.origin + '/developer')
        await expect(self.page.get_by_role('heading', name='开发接入', exact=True)).to_be_visible()
        await self.page.get_by_role('button', name='新建应用', exact=True).click()
        dialog = self.page.get_by_role('dialog')
        await expect(dialog.get_by_label('应用编码', exact=True)).to_have_count(0)
        await dialog.get_by_placeholder('例如内部智能工具').fill('团队工具')
        await dialog.get_by_role('button', name=re.compile(r'^保\s*存$')).click()
        await expect(dialog).not_to_be_visible()
        self.assertIn({'name': '团队工具'}, self.posts)
        self.assertNotIn('code', self.posts[-1])

    async def test_application_codes_are_not_presented_in_list_or_details(self):
        await self.page.goto(self.origin + '/developer')
        row = self.page.get_by_role('button', name='管理应用“内部工具”', exact=True)
        await expect(row).to_be_visible()
        await expect(row).not_to_contain_text('internal-tools')
        self.assertNotIn('application-code', await row.get_attribute('aria-describedby'))
        await row.click()
        await expect(self.page.get_by_role('heading', name='内部工具', exact=True)).to_be_visible()
        await expect(self.page.get_by_text('应用编码', exact=True)).to_have_count(0)
        await expect(self.page.get_by_text('internal-tools', exact=True)).to_have_count(0)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.app['code'], 'internal-tools')

    async def test_unconfirmed_application_creation_blocks_accidental_retry(self):
        submissions = []
        async def unavailable(route):
            if route.request.method != 'POST':
                await self.respond(route)
                return
            submissions.append(route.request.post_data_json)
            await route.fulfill(status=503, json={'error': {'code': 'unavailable', 'message': 'unknown'}})
        await self.page.route(self.origin + '/api/developer/applications', unavailable)
        await self.page.goto(self.origin + '/developer')
        await self.page.get_by_role('button', name='新建应用', exact=True).click()
        dialog = self.page.get_by_role('dialog', name='新建应用', exact=True)
        await dialog.get_by_placeholder('例如内部智能工具').fill('团队应用')
        save = dialog.get_by_role('button', name=re.compile(r'^保\s*存$'))
        await save.click()
        await expect(dialog.get_by_text('创建结果暂未确认，请先刷新应用列表核对，避免重复创建。', exact=True)).to_be_visible()
        await expect(save).to_be_disabled()
        self.assertEqual(submissions, [{'name': '团队应用'}])

    async def test_key_is_shown_once_copied_and_never_persisted(self):
        await self.open_details()
        await self.page.get_by_role('tab', name='访问密钥', exact=True).click()
        await self.page.get_by_role('button', name='创建密钥', exact=True).click()
        dialog = self.page.get_by_role('dialog')
        await dialog.get_by_label('密钥名称', exact=True).fill('客户端')
        await dialog.get_by_role('checkbox', name=re.compile('模型调用')).check()
        await dialog.locator('.ant-select-selector').click()
        await self.page.locator('.ant-select-item-option-content').filter(has_text='日常助手').click()
        await dialog.get_by_role('button', name=re.compile(r'^创\s*建$')).click()
        issued = self.page.get_by_role('dialog').filter(has_text='访问密钥已生成')
        await expect(issued.get_by_text(self.secret, exact=True)).to_be_visible()
        await issued.get_by_role('button', name='复制访问密钥', exact=True).click()
        self.assertEqual(await read_clipboard(self.page), self.secret)
        await issued.get_by_role('button', name='我已保存', exact=True).click()
        await expect(self.page.get_by_text(self.secret, exact=True)).to_have_count(0)
        storage = await self.page.evaluate('JSON.stringify({local: {...localStorage}, session: {...sessionStorage}, cookie: document.cookie})')
        self.assertNotIn(self.secret, storage)
        await self.page.reload()
        await expect(self.page.get_by_text('客户端', exact=True)).to_be_visible()
        await expect(self.page.get_by_text(self.secret, exact=True)).to_have_count(0)

    async def test_unknown_application_usage_is_not_displayed_as_zero_cost(self):
        await self.open_details()
        await self.page.get_by_role('tab', name='调用记录', exact=True).click()
        await expect(self.page.get_by_text('待核对', exact=True)).not_to_have_count(0)
        await expect(self.page.get_by_text('0.000000', exact=True)).to_have_count(0)
        await self.page.set_viewport_size({'width': 375, 'height': 812})
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'))

    async def test_api_docs_use_platform_ids_and_current_public_url(self):
        await self.page.goto(self.origin + '/developer?view=docs')
        await expect(self.page.get_by_role('heading', name='API 说明', exact=True)).to_be_visible()
        await expect(self.page.get_by_text(self.origin + '/api/v1', exact=True)).to_be_visible()
        nav = self.page.get_by_role('navigation', name='API 文档目录', exact=True)
        await nav.get_by_text('推理 API', exact=True).click()
        await expect(self.page.get_by_text(self.origin + '/v1', exact=True)).to_be_visible()
        await expect(nav.get_by_role('link', name='GET 查询允许的模型', exact=True)).to_be_visible()
        for title in ('向量生成', '文本排序'):
            await expect(nav.get_by_role('link', name=f'POST {title}', exact=True)).to_be_visible()
        for protocol in ('Chat Completions', 'Responses'):
            title = f'对话生成（{protocol}）'
            await nav.get_by_role('link', name=f'POST {title}', exact=True).click()
            await expect(self.page.get_by_role('heading', name=title, exact=True)).to_be_in_viewport()
        swagger = self.page.locator('a[href="/api/developer/docs/inference"]')
        await expect(swagger).to_have_text('在线调试')
        await expect(self.page.get_by_text('upstream-private', exact=True)).to_have_count(0)

    async def test_api_docs_distinguish_agent_text_and_report_examples(self):
        await self.page.goto(self.origin + '/developer?view=docs')
        nav = self.page.get_by_role('navigation', name='API 文档目录', exact=True)
        await nav.get_by_text('推理 API', exact=True).click()
        examples = self.page.locator('.api-doc-example')
        for label, has_file in [('已生成报告', True), ('缺少脚本执行权限，仅返回文字', False)]:
            for media in ['application/json', 'text/event-stream']:
                example = examples.filter(has_text=label).filter(has_text=media)
                await example.locator('summary').click()
                content = await example.locator('pre').inner_text()
                self.assertEqual('output_files' in content, has_file)
                self.assertEqual('skill_execution' in content, has_file)
                self.assertEqual('[DONE]' in content, media == 'text/event-stream')
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'))

    async def test_api_docs_nested_navigation_preserves_operations_and_deep_links(self):
        await self.page.goto(self.origin + '/developer?view=docs')
        # The browser uses the same DNS mapping and origin as the documentation UI.
        response = await self.page.evaluate('''async () => {
            const response = await fetch('/api/developer/openapi/resources-v1.json')
            return {status: response.status, schema: await response.json()}
        }''')
        self.assertEqual(response['status'], 200)
        schema = response['schema']
        operations = [operation for methods in schema['paths'].values()
                      for method, operation in methods.items()
                      if method in {'get', 'post', 'put', 'patch', 'delete'}]
        query = schema['paths']['/api/v1/knowledge-bases/{base_id}/query']['post']
        anchor = 'api-' + query['operationId']
        nav = self.page.get_by_role('navigation', name='API 文档目录', exact=True)
        knowledge = nav.locator('summary').filter(has_text='知识库')
        await expect(knowledge).to_have_count(1)
        await expect(knowledge).to_have_attribute('aria-expanded', 'false')
        await knowledge.click()
        search = nav.locator('summary').filter(has_text='检索与索引')
        await expect(search).to_be_visible()
        link = nav.locator(f'a[href="#{anchor}"]')
        await expect(link).to_be_hidden()
        await search.click()
        await link.click()
        await expect(link).to_have_attribute('aria-current', 'location')
        await expect(self.page.locator(f'#{anchor} h2')).to_be_in_viewport()
        self.assertEqual(urlparse(self.page.url).fragment, anchor)
        await knowledge.click()
        await expect(link).to_be_hidden()
        self.assertEqual(urlparse(self.page.url).fragment, anchor)
        await self.page.reload()
        await expect(link).to_be_visible()
        await expect(knowledge).to_have_attribute('aria-expanded', 'true')
        await expect(search).to_have_attribute('aria-expanded', 'true')
        await expect(self.page.locator(f'#{anchor} h2')).to_be_in_viewport()
        hrefs = await nav.locator('a').evaluate_all('(links) => links.map((link) => link.hash)')
        expected = {'#api-' + operation['operationId'] for operation in operations}
        self.assertEqual({href for href in hrefs if href in expected}, expected)
        self.assertEqual(len([href for href in hrefs if href in expected]), len(expected))
        await self.page.get_by_text('推理 API', exact=True).click()
        await expect(nav.locator('summary').filter(has_text='模型调用')).to_be_visible()
        await expect(nav.locator('summary').filter(has_text='知识库')).to_have_count(0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
