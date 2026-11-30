"""Application composition reads only currently authorized resource previews."""
import asyncio
import contextlib
import re
import unittest
from urllib.parse import urlparse

from playwright.async_api import expect
from console_regressions import ConsoleUIRegressions


def rights(*modules):
    return [f'{module}:{action}' for module in modules for action in ['enabled', 'read']]


class FrontendCompositionRegressions(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = ConsoleUIRegressions.asyncTearDown

    async def asyncSetUp(self):
        await ConsoleUIRegressions.asyncSetUp(self)
        self.user = {'id': 'u1', 'username': 'preview-reader', 'is_admin': False,
            'permissions': rights('platform:overview', 'platform:models', 'platform:agents', 'platform:knowledge', 'platform:skills', 'platform:developer', 'platform:usage', 'platform:chat', 'platform:work')}
        self.overview_unavailable = False
        self.reads = []

    async def respond(self, route):
        path = urlparse(route.request.url).path
        self.reads.append(path)
        if path == '/api/auth/me':
            return await route.fulfill(json=self.user)
        if path == '/api/overview':
            if self.overview_unavailable:
                return await route.fulfill(
                    status=503, json={'error': {'code': 'overview_unavailable', 'message': '工作台暂不可用'}}
                )
            return await route.fulfill(json=self.overview_payload())
        return await ConsoleUIRegressions.respond(self, route)

    def overview_payload(self):
        resources = [
            {'kind': kind, 'id': identifier, 'name': name, 'status': 'enabled',
             'occurred_at': '2026-11-16T02:24:00Z', 'action': 'used'}
            for kind, identifier, name, module in (
                ('model', 'm1', '核对模型', 'models'),
                ('agent', 'a1', '核对助手', 'agents'),
                ('knowledge', 'k1', '核对知识库', 'knowledge'),
                ('skill', 's1', '核对技能', 'skills'),
            )
            if f'platform:{module}:enabled' in self.user['permissions']
        ]
        return {'scope': 'mine', 'can_view_platform': False, 'period_days': 7, 'timezone': 'Asia/Shanghai',
                'observed_at': '2026-11-16T03:00:00Z', 'metrics': None, 'credits': None,
                'recent': resources, 'activities': [], 'alerts': []}

    async def refresh_identity(self):
        await self.page.evaluate("async () => { const m = await import('/src/modules/identity/public.ts'); await m.restoreIdentity(true) }")

    async def test_recent_resources_grouping_and_links_remain(self):
        await self.page.goto(self.origin + '/overview')
        recent = self.page.get_by_role('region', name='最近调用资源', exact=True)
        await expect(recent.get_by_role('link', name=re.compile(r'核对模型$'))).to_have_attribute('href', '/models')
        await expect(recent.get_by_role('link', name=re.compile(r'核对助手$'))).to_have_attribute('href', '/agents/a1')
        await recent.get_by_role('button', name='知识库', exact=True).click()
        await expect(recent.locator('tbody tr')).to_have_count(1)
        await expect(recent.get_by_role('link', name=re.compile(r'核对知识库$'))).to_have_attribute('href', '/knowledge/k1')
        await recent.get_by_role('button', name='技能', exact=True).click()
        await expect(recent.locator('tbody tr')).to_have_count(1)
        await expect(recent.get_by_role('link', name=re.compile(r'核对技能$'))).to_have_attribute('href', '/skills?tab=mine')
        navigation = self.page.get_by_role('navigation', name='主导航', exact=True)
        for label in ['工作台', '对话体验', '模型目录', '智能助手', '技能', '工作空间', '知识库', '开发接入', '用量与调用']:
            await expect(navigation.get_by_role('link', name=label, exact=True)).to_be_visible()
        await expect(navigation.get_by_role('link', name='凭据管理', exact=True)).to_have_count(0)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.errors, [])
        self.assertEqual(self.unexpected, [])

    async def test_revocation_clears_already_visible_resource_names_and_stops_new_reads(self):
        await self.page.goto(self.origin + '/overview')
        knowledge = self.page.get_by_role('link', name=re.compile(r'核对知识库$'))
        await expect(knowledge).to_be_visible()
        self.user['permissions'].remove('platform:knowledge:enabled')
        before = self.reads.count('/api/knowledge/bases')
        await self.refresh_identity()
        await expect(knowledge).to_have_count(0)
        await expect(self.page.get_by_role('button', name='知识库', exact=True)).to_have_count(0)
        await self.page.get_by_role('button', name='刷新工作台', exact=True).click()
        await expect(self.page.get_by_role('region', name='工作台', exact=True)).to_have_attribute('aria-busy', 'false')
        await expect(knowledge).to_have_count(0)
        self.assertEqual(self.reads.count('/api/knowledge/bases'), before)
        await expect(self.page.get_by_role('link', name=re.compile(r'核对模型$'))).to_be_visible()

    async def test_late_old_resource_read_cannot_restore_a_revoked_section(self):
        started, release, returned = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def delay(route):
            old_response = self.overview_payload()
            started.set()
            await release.wait()
            with contextlib.suppress(Exception):
                await route.fulfill(json=old_response)
            returned.set()

        await self.page.route(lambda url: urlparse(url).path == '/api/overview', delay, times=1)
        try:
            await self.page.goto(self.origin + '/overview')
            await asyncio.wait_for(started.wait(), 5)
            self.user['permissions'].remove('platform:knowledge:enabled')
            await self.refresh_identity()
            await expect(self.page.get_by_role('link', name=re.compile(r'核对模型$'))).to_be_visible()
        finally:
            release.set()
        await asyncio.wait_for(returned.wait(), 5)
        await expect(self.page.get_by_role('link', name=re.compile(r'核对知识库$'))).to_have_count(0)
        self.assertEqual(self.errors, [])

    async def test_overview_failure_is_visible_and_can_be_retried(self):
        self.overview_unavailable = True
        await self.page.goto(self.origin + '/overview')
        await expect(self.page.get_by_role('alert')).to_contain_text('工作台暂不可用')
        self.overview_unavailable = False
        await self.page.get_by_role('button', name=re.compile(r'^重\s*试$')).click()
        await expect(self.page.get_by_role('link', name=re.compile(r'核对助手$'))).to_be_visible()
        await expect(self.page.get_by_role('alert')).to_have_count(0)
        self.assertEqual(self.errors, [])

    async def test_navigation_group_preference_and_mobile_links_remain_accessible(self):
        await self.page.goto(self.origin + '/overview')
        nav = self.page.get_by_role('navigation', name='主导航', exact=True)
        resources = nav.get_by_role('button', name='资源', exact=True)
        await resources.click()
        await expect(resources).to_have_attribute('aria-expanded', 'false')
        await self.page.reload()
        await expect(resources).to_have_attribute('aria-expanded', 'false')
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        await self.page.get_by_role('button', name='打开主菜单', exact=True).click()
        drawer = self.page.locator('.platform-mobile-drawer')
        await drawer.get_by_role('button', name='资源', exact=True).click()
        await expect(drawer.get_by_role('link', name='知识库', exact=True)).to_be_visible()
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
