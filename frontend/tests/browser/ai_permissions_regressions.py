"""AI capabilities preserve basic use and restrict platform management controls."""
import unittest
from urllib.parse import parse_qs, urlparse

from playwright.async_api import expect
from developer_regressions import DeveloperBoundary
from files_regressions import FILE
from permission_fixture import granted_permissions


class AIPermissionsRegressions(DeveloperBoundary):
    async def asyncSetUp(self):
        self.permissions = granted_permissions('platform:models:read')
        self.requests = []
        self.file_rows = []
        await super().asyncSetUp()

    async def respond(self, route):
        request = route.request
        path = urlparse(request.url).path
        self.requests.append((request.method, path, parse_qs(urlparse(request.url).query)))
        if path == '/api/auth/me':
            return await route.fulfill(json={'id': 'user-1', 'username': 'member', 'is_admin': False, 'permissions': self.permissions})
        if path == '/api/models/connections':
            if 'ai:credentials:read' not in self.permissions:
                return await route.fulfill(status=403, json={'error': {'code': 'forbidden', 'message': '无模型管理权限'}})
            return await route.fulfill(json=[{'id': 'connection-1', 'name': '团队服务', 'provider': 'openai_compatible', 'base_url': 'http://provider.example/v1', 'has_api_key': True, 'enabled': True}])
        if path == '/api/billing/models/model-1/rates' and request.method == 'GET':
            return await route.fulfill(json=[])
        if path == '/api/models/model-1/rate-cards':
            return await route.fulfill(json=[])
        if path == '/api/models/model-1/trial' and request.method == 'POST':
            return await route.fulfill(status=201, json={'id': 'test-run', 'resource_type': 'connection_test', 'resource_id': 'model-1', 'status': 'completed', 'attempt_id': 'attempt-1', 'attempt_no': 1, 'revision': 1, 'projection_seq': 1, 'text': '连接成功', 'error': None, 'created_at': '2026-10-23T00:00:00Z', 'usage': {'input_tokens': 1, 'output_tokens': 1, 'status': 'known'}})
        skill = {'id': 'skill-1', 'slug': 'example', 'name': '示例技能', 'description': '基础使用技能', 'package_version': '1.0.0', 'version': 1, 'status': 'enabled', 'source': 'upload', 'revision_id': 'revision-1', 'content_hash': 'hash-1', 'file_count': 1, 'total_bytes': 123, 'created_at': '2026-10-23T00:00:00Z', 'updated_at': '2026-10-23T00:00:00Z'}
        if path == '/api/skills':
            return await route.fulfill(json={'items': [skill], 'total': 1, 'page': 1, 'page_size': 12})
        if path in ['/api/skills/skill-1', '/api/skills/skill-1/status']:
            return await route.fulfill(json={**skill, 'status': 'disabled'} if request.method == 'PATCH' else skill)
        if path == '/api/skills/skill-1/content':
            return await route.fulfill(json={'content': '技能正文'})
        if path == '/api/knowledge/bases':
            return await route.fulfill(json=[])
        if path == '/api/knowledge/capabilities':
            return await route.fulfill(json={'milvus_configured': True, 'milvus_available': True, 'native_formats': ['txt'], 'graph_available': False, 'mineru_available': False})
        if path == '/api/files/policy':
            return await route.fulfill(json={'retention_days': 30, 'reminder_days': 7, 'version': 1})
        if path in ['/api/files/policies', '/api/files/reconcile/issues', '/api/files/jobs', '/api/files/users', '/api/files/reminders']:
            return await route.fulfill(json=[])
        if path == '/api/files/reconcile/stats':
            return await route.fulfill(json={'open': 0, 'resolved': 0, 'ignored': 0, 'quarantined': 0})
        if path == '/api/files':
            return await route.fulfill(json={'items': self.file_rows, 'total': len(self.file_rows), 'page': 1, 'page_size': 20})
        if path == '/api/files/file-1':
            return await route.fulfill(json=self.file_rows[0])
        if path == '/api/files/stats':
            return await route.fulfill(json={'total_count': 0, 'total_bytes': 0, 'active_count': 0, 'deleted_count': 0, 'public_count': 0, 'public_bytes': 0, 'private_bytes': 0, 'expired_count': 0, 'retention_expiring_count': 0, 'acl_expiring_count': 0})
        return await super().respond(route)

    async def assert_no_model_management(self):
        for label in ['接入模型', '新增凭据', '编辑模型', '费率配置', '测试模型', '更多操作', '更多模型操作']:
            await expect(self.page.get_by_role('button', name=label, exact=True)).to_have_count(0)
        await expect(self.page.locator('.model-item').get_by_role('switch')).to_have_count(0)
        await expect(self.page.get_by_role('tab', name='凭据管理', exact=True)).to_have_count(0)

    async def open_models(self):
        await self.page.goto(self.origin + '/models')
        await expect(self.page).to_have_url(self.origin + '/models')
        await expect(self.page.get_by_role('heading', name='模型目录', exact=True)).to_be_visible()
        mobile_menu = self.page.get_by_role('button', name='打开主菜单', exact=True)
        is_mobile = await mobile_menu.count() > 0
        if is_mobile:
            await mobile_menu.click()
        link = self.page.get_by_role('navigation', name='主导航', exact=True).get_by_role('link', name='模型目录', exact=True)
        await expect(link).to_be_visible()
        await expect(link).to_have_attribute('href', '/models')
        if is_mobile:
            await link.click()
            await expect(link).not_to_be_visible()

    async def open_storage_tool(self, label):
        await self.page.get_by_role('button', name='高级管理', exact=True).click()
        await self.page.get_by_role('menuitem', name=label, exact=True).click()

    async def test_basic_user_sees_published_models_without_management_requests_on_desktop_and_mobile(self):
        for width in [1440, 1920]:
            with self.subTest(width=width):
                await self.page.set_viewport_size({'width': width, 'height': 900})
                await self.open_models()
                await expect(self.page.get_by_text('日常助手', exact=True)).to_be_visible()
                await self.assert_no_model_management()
                await self.page.get_by_role('button', name='查看模型详情：日常助手', exact=True).click()
                detail = self.page.locator('.model-detail-modal[role="dialog"], .model-detail-modal [role="dialog"]')
                await expect(detail).to_contain_text('model-1')
                for label in ['测试模型', '更多模型操作']:
                    await expect(detail.get_by_role('button', name=label, exact=True)).to_have_count(0)
                await expect(detail.get_by_role('switch')).to_have_count(0)
        self.assertFalse(any(path == '/api/models/connections' for _, path, _ in self.requests))
        self.assertFalse(any(query.get('include_disabled') == ['true'] for _, path, query in self.requests if path == '/api/models'))
        self.assertFalse(any('rate-cards' in path for _, path, _ in self.requests))

    async def test_model_reader_sees_credentials_without_mutation_or_test_controls(self):
        self.permissions = granted_permissions('platform:models:config_read', 'ai:credentials:read')
        await self.open_models()
        await expect(self.page.get_by_text('日常助手', exact=True)).to_be_visible()
        for label in ['接入模型', '新增凭据', '编辑模型', '费率配置', '测试模型', '更多操作', '更多模型操作']:
            await expect(self.page.get_by_role('button', name=label, exact=True)).to_have_count(0)
        await self.page.get_by_role('button', name='查看模型详情：日常助手', exact=True).click()
        detail = self.page.locator('.model-detail-modal[role="dialog"], .model-detail-modal [role="dialog"]')
        await expect(detail).to_contain_text('团队服务')
        for label in ['测试模型', '更多模型操作']:
            await expect(detail.get_by_role('button', name=label, exact=True)).to_have_count(0)
        await expect(detail.get_by_role('switch')).to_have_count(0)
        await detail.get_by_role('button', name='Close', exact=True).click()
        await expect(detail).to_be_hidden()
        await self.page.goto(self.origin + '/credentials')
        await expect(self.page.get_by_role('region', name='凭据列表', exact=True).get_by_text('团队服务', exact=True)).to_be_visible()
        await expect(self.page.get_by_role('button', name='编辑凭据', exact=True)).to_have_count(0)
        await expect(self.page.get_by_role('button', name='更多凭据操作', exact=True)).to_have_count(0)

    async def test_rates_reader_can_view_history_but_cannot_create_a_price(self):
        self.permissions = granted_permissions('platform:models:read', 'ai:rates:read')
        await self.open_models()
        await self.page.get_by_role('button', name='查看模型详情：日常助手', exact=True).click()
        detail = self.page.locator('.model-detail-modal[role="dialog"], .model-detail-modal [role="dialog"]')
        await detail.get_by_role('button', name='更多模型操作', exact=True).click()
        await self.page.get_by_role('menuitem', name='费率配置', exact=True).click()
        dialog = self.page.get_by_role('dialog', name='费率配置', exact=True)
        await expect(dialog.get_by_role('heading', name='当前积分价格', exact=True)).to_be_visible()
        await expect(dialog.get_by_role('button', name='保存价格', exact=True)).to_have_count(0)
        await expect(dialog.get_by_label('备注', exact=True)).to_have_count(0)
        await expect(dialog.get_by_role('tab')).to_have_count(0)
        await expect(dialog.get_by_label('币种', exact=True)).to_have_count(0)
        await expect(dialog.get_by_label('输入积分 / 百万 Token', exact=True)).to_be_disabled()
        self.assertFalse(any(method != 'GET' for method, _, _ in self.requests))

    async def test_model_writer_can_onboard_without_receiving_test_or_rate_permissions(self):
        self.permissions = granted_permissions('platform:models:create', 'platform:models:update', 'platform:models:delete', 'platform:models:toggle')
        await self.open_models()
        await expect(self.page.get_by_role('button', name='接入模型', exact=True)).to_be_enabled()
        await self.page.get_by_role('button', name='查看模型详情：日常助手', exact=True).click()
        detail = self.page.locator('.model-detail-modal[role="dialog"], .model-detail-modal [role="dialog"]')
        await detail.get_by_role('button', name='更多模型操作', exact=True).click()
        await expect(self.page.get_by_role('menuitem', name='编辑模型', exact=True)).to_be_visible()
        await expect(self.page.get_by_role('button', name='测试模型', exact=True)).to_have_count(0)
        await expect(self.page.get_by_role('menuitem', name='费率配置', exact=True)).to_have_count(0)

    async def test_storage_reader_sees_rules_without_global_inspection_or_write_controls(self):
        self.permissions = granted_permissions('ai:storage:read')
        await self.page.goto(self.origin + '/admin/storage')
        await expect(self.page.get_by_role('heading', name='存储管理', exact=True)).to_be_visible()
        await self.page.get_by_role('button', name='用户菜单', exact=True).click()
        await expect(self.page.get_by_role('link', name='后台管理', exact=True)).to_be_visible()
        await self.page.keyboard.press('Escape')
        await self.open_storage_tool('保留规则')
        drawer = self.page.locator('.ant-drawer-open .ant-drawer-content').filter(has_text='业务引用保留')
        await expect(drawer).to_be_visible()
        await expect(drawer.get_by_role('button', name='新增策略', exact=True)).to_have_count(0)
        await expect(drawer.get_by_role('button', name='修改期限', exact=True)).to_have_count(0)
        await drawer.get_by_role('button', name='Close', exact=True).click()
        await self.page.get_by_role('button', name='高级管理', exact=True).click()
        await expect(self.page.get_by_role('menuitem', name='存储检查', exact=True)).to_have_count(0)
        self.assertFalse(any('/reconcile/' in path or path.endswith('/jobs') for _, path, _ in self.requests))

    async def test_storage_inspection_reader_can_view_checks_without_running_them(self):
        self.permissions = granted_permissions('ai:storage:inspect')
        await self.page.goto(self.origin + '/admin/storage')
        await self.open_storage_tool('存储检查')
        drawer = self.page.locator('.ant-drawer-open .ant-drawer-content').filter(has_text='存储检查')
        await expect(drawer).to_be_visible()
        await expect(drawer.get_by_role('button', name='开始检查', exact=True)).to_have_count(0)
        self.assertFalse(any(method != 'GET' for method, _, _ in self.requests))

    async def test_model_tester_can_test_without_model_or_rate_management(self):
        self.permissions = granted_permissions('platform:models:test')
        await self.open_models()
        await self.page.get_by_role('button', name='查看模型详情：日常助手', exact=True).click()
        detail = self.page.locator('.model-detail-modal[role="dialog"], .model-detail-modal [role="dialog"]')
        await expect(detail.get_by_role('button', name='更多模型操作', exact=True)).to_have_count(0)
        await expect(detail.get_by_role('switch')).to_have_count(0)
        await detail.get_by_role('button', name='测试模型', exact=True).click()
        test = self.page.locator('.model-trial-modal[role="dialog"]')
        await test.get_by_role('button', name='提交测试', exact=True).click()
        await expect(test).to_contain_text('测试完成')
        for label in ['接入模型', '编辑模型', '费率配置']:
            await expect(self.page.get_by_role('button', name=label, exact=True)).to_have_count(0)
        await expect(self.page.get_by_role('tab', name='凭据管理', exact=True)).to_have_count(0)
        self.assertTrue(any(method == 'POST' and path.endswith('/trial') for method, path, _ in self.requests))
        self.assertFalse(any(path == '/api/models/connections' for _, path, _ in self.requests))

    async def test_skill_writer_upload_route_opens_personal_skill_controls(self):
        await self.page.route('**/api/skills/skill-1/references', lambda route: route.fulfill(json={'references': []}))
        self.permissions = granted_permissions('platform:skills:create', 'platform:skills:update', 'platform:skills:delete', 'platform:skills:toggle')
        await self.page.goto(self.origin + '/skills?action=upload')
        await expect(self.page.get_by_text('示例技能', exact=True)).to_be_visible()
        await expect(self.page.get_by_role('button', name='上传技能', exact=True)).to_be_enabled()
        dialog = self.page.get_by_role('dialog', name='上传技能', exact=True)
        await expect(dialog).to_be_visible()
        await dialog.get_by_role('button', name='Close', exact=True).click()
        await expect(dialog).not_to_be_visible()
        await self.page.locator('.skill-item').get_by_role('button', name='示例技能', exact=True).click()
        detail = self.page.locator('.skill-detail-modal[role="dialog"]')
        await expect(self.page.get_by_text('技能正文', exact=True)).to_be_visible()
        await expect(detail.get_by_role('switch')).to_be_enabled()
        await detail.get_by_role('button', name='更多技能操作', exact=True).click()
        await expect(self.page.get_by_role('menuitem', name='删除技能', exact=True)).to_be_enabled()
        self.assertFalse(any(method != 'GET' for method, _, _ in self.requests))
        await detail.get_by_role('switch').click()
        await expect(detail.get_by_role('switch')).not_to_be_checked()
        self.assertTrue(any(method == 'PATCH' and path.endswith('/status') for method, path, _ in self.requests))

    async def test_skill_writer_has_upload_and_status_controls_without_admin_identity(self):
        await self.page.route('**/api/skills/skill-1/references', lambda route: route.fulfill(json={'references': []}))
        self.permissions = granted_permissions('platform:skills:create', 'platform:skills:update', 'platform:skills:delete', 'platform:skills:toggle')
        await self.page.goto(self.origin + '/skills?tab=mine')
        await expect(self.page.get_by_role('button', name='上传技能', exact=True)).to_be_visible()
        await self.page.locator('.skill-item').get_by_role('button', name='示例技能', exact=True).click()
        detail = self.page.locator('.skill-detail-modal[role="dialog"]')
        await expect(self.page.get_by_text('技能正文', exact=True)).to_be_visible()
        await detail.get_by_role('switch').click()
        await expect(detail.get_by_role('switch')).not_to_be_checked()
        self.assertTrue(any(method == 'PATCH' and path.endswith('/status') for method, path, _ in self.requests))

    async def test_storage_writer_can_open_new_and_legacy_paths_without_system_admin_access(self):
        self.permissions = granted_permissions('ai:storage:configure', 'ai:storage:inspect', 'ai:storage:maintain', 'ai:storage:acl', 'ai:storage:transfer', 'ai:storage:delete')
        for path in ['/knowledge/storage', '/files', '/system/file']:
            with self.subTest(path=path):
                await self.page.goto(self.origin + path)
                await expect(self.page.get_by_role('heading', name='存储管理', exact=True)).to_be_visible()
                await self.page.get_by_role('button', name='用户菜单', exact=True).click()
                await expect(self.page.get_by_role('link', name='后台管理', exact=True)).to_be_visible()
                await self.page.keyboard.press('Escape')
        await self.open_storage_tool('存储检查')
        await expect(self.page.get_by_role('button', name='开始检查', exact=True)).to_be_visible()

    async def test_storage_writer_cannot_manage_another_owners_visible_file(self):
        self.permissions = granted_permissions('ai:storage:configure', 'ai:storage:maintain', 'ai:storage:acl', 'ai:storage:transfer', 'ai:storage:delete')
        self.file_rows = [{**FILE, 'owner_id': 'another-user', 'access': 'public'}]
        await self.page.goto(self.origin + '/knowledge/storage')
        await expect(self.page.get_by_role('button', name='查看文件：业务报告', exact=True)).to_be_visible()
        for label in ['访问权限：业务报告', '转移文件：业务报告', '删除文件：业务报告']:
            await expect(self.page.get_by_role('button', name=label, exact=True)).to_have_count(0)
            await expect(self.page.get_by_role('menuitem', name=label, exact=True)).to_have_count(0)
        await expect(self.page.get_by_role('button', name='更多操作：业务报告', exact=True)).to_have_count(0)
        await expect(self.page.get_by_role('checkbox', name='选择文件：业务报告', exact=True)).to_be_disabled()
        await self.page.get_by_role('button', name='查看文件：业务报告', exact=True).click()
        await expect(self.page.get_by_role('button', name='编辑文件信息', exact=True)).to_have_count(0)

    async def test_storage_reader_cannot_mutate_even_owned_files(self):
        self.permissions = granted_permissions('ai:storage:read')
        self.file_rows = [dict(FILE)]
        await self.page.goto(self.origin + '/knowledge/storage')
        await self.page.get_by_role('button', name='更多操作：业务报告', exact=True).click()
        for label in ['访问权限：业务报告', '转移文件：业务报告']:
            await expect(self.page.get_by_role('menuitem', name=label, exact=True)).to_have_count(0)
        await self.page.keyboard.press('Escape')
        await expect(self.page.get_by_role('button', name='删除文件：业务报告', exact=True)).to_have_count(0)
        await self.page.get_by_role('button', name='查看文件：业务报告', exact=True).click()
        await expect(self.page.get_by_role('button', name='编辑文件信息', exact=True)).to_have_count(0)
        self.assertFalse(any(method != 'GET' for method, _, _ in self.requests))


if __name__ == '__main__':
    unittest.main(verbosity=2)
