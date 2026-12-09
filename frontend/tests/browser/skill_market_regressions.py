"""Market and personal skill behavior through the actual Vue UI."""
import asyncio
import contextlib
import re
import unittest
from urllib.parse import parse_qs, urlparse

from playwright.async_api import expect
from developer_regressions import DeveloperBoundary


class SkillMarketRegressions(DeveloperBoundary):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.personal = {'id': 'personal-1', 'slug': 'team-notes', 'name': '团队笔记',
            'description': '整理团队资料和行动事项', 'package_version': '1.0.0', 'version': 1,
            'status': 'enabled', 'source': 'upload', 'revision_id': 'revision-1',
            'content_hash': 'hash-1', 'file_count': 1, 'total_bytes': 120}
        self.published = {**self.personal, 'id': 'published-1', 'slug': 'platform.published-1',
            'name': '深度研究', 'description': '整理研究目标、资料依据与结论', 'source': 'platform'}
        self.items = [self.published, self.personal]
        self.member_permissions = None
        self.reads, self.uploads = [], []
        self.publication_requests = []
        self.applications = []
        self.confirms = 0

    async def respond(self, route):
        request = route.request
        path = urlparse(request.url).path
        if path == '/api/auth/me' and self.member_permissions is not None:
            await route.fulfill(json={
                'id': 'user-1', 'username': 'member', 'is_admin': False, 'permissions': self.member_permissions,
            })
        elif path == '/api/skills':
            query = parse_qs(urlparse(request.url).query)
            source = query.get('source', [''])[0]
            self.reads.append(source)
            keyword = query.get('search', [''])[0]
            status = query.get('status', [''])[0]
            rows = [
                item for item in self.items
                if (not source or item['source'] == source)
                and (not status or item['status'] == status)
                and keyword in (item['name'] + ' ' + item['description'])
            ]
            await route.fulfill(json={'items': rows, 'total': len(rows), 'page': 1, 'page_size': 24})
        elif path == '/api/skills/import/prepare':
            self.uploads.append(request.post_data_buffer)
            await route.fulfill(status=201, json={**self.personal, 'draft_id': 'draft-1',
                'expires_at': '2099-01-01T00:00:00Z', 'action': 'install',
                'target_skill_id': None, 'expected_version': None, 'current_package_version': None})
        elif path == '/api/skills/import/draft-1/confirm':
            self.confirms += 1
            self.items.append(self.personal)
            await route.fulfill(status=201, json=self.personal)
        elif path == '/api/skills/personal-1/platform':
            self.publication_requests.append((request.method, request.post_data_json))
            if request.method == 'PUT':
                application = {
                    'id': f'application-{len(self.applications) + 1}',
                    'name': self.personal['name'], 'owner_name': '测试用户',
                    'package_version': self.personal['package_version'], 'reason': request.post_data_json['reason'],
                    'revision_id': self.personal['revision_id'], 'status': 'pending', 'review_note': '',
                }
                self.applications.insert(0, application)
                await route.fulfill(json=application)
            else:
                self.items = [
                    item for item in self.items
                    if (item['source'], item['id']) != ('platform', self.personal['id'])
                ]
                self.personal.update(platform_revision_id=None, version=self.personal['version'] + 1)
                await route.fulfill(status=204)
        elif path == '/api/skills/platform/applications':
            await route.fulfill(json=self.applications)
        elif path.startswith('/api/skills/platform/applications/'):
            identifier, action = path.split('/')[-2:]
            application = next(item for item in self.applications if item['id'] == identifier)
            if action == 'content':
                await route.fulfill(json={'content': '# 送审技能说明'})
            else:
                if action == 'review' and request.post_data_json['approve']:
                    application.update(
                        status='approved', reviewer_name='审批员', reviewer_username='reviewer',
                        reviewed_at='2026-10-23T01:00:00Z',
                    )
                    self.personal.update(
                        platform_revision_id=application['revision_id'], version=self.personal['version'] + 1
                    )
                    self.items.append({**self.personal, 'source': 'platform', 'slug': 'platform.personal-1'})
                elif action == 'review':
                    application.update(status='rejected', review_note=request.post_data_json['note'])
                else:
                    application['status'] = 'withdrawn'
                await route.fulfill(json=application)
        elif path.startswith('/api/skills/platform/'):
            identifier = path.rsplit('/', 1)[1]
            published = next(item for item in self.items if item['source'] == 'platform' and item['id'] == identifier)
            await route.fulfill(json={
                'skill': published,
                'content': '# 已发布的操作说明\n\n整理资料并验证结论。\n\n## 交付检查\n\n逐项核对引用。',
            })
        elif path.startswith('/api/skills/') and path.endswith('/content'):
            await route.fulfill(json={'content': '# 技能说明\n\n按目标梳理资料，保留事实与行动事项。'})
        elif path.startswith('/api/skills/'):
            item = self.published if 'published-1' in path else self.personal
            if path.endswith('/status'):
                item.update(status=request.post_data_json['status'], version=item['version']+1)
            await route.fulfill(json=item)
        else:
            await super().respond(route)

    async def test_market_is_default_and_published_skills_only_offer_withdrawal(self):
        await self.page.goto(self.origin + '/skills')
        await expect(self.page.get_by_role('link', name='技能', exact=True)).to_be_visible()
        await expect(self.page.get_by_role('heading', name='技能', exact=True)).to_be_visible()
        await expect(self.page.get_by_role('tab', name='平台技能', exact=True)).to_have_attribute('aria-selected', 'true')
        await expect(self.page.locator('.skill-item')).to_have_count(1)
        await expect(self.page.locator('.skill-item')).to_contain_text('深度研究')
        await expect(self.page.get_by_role('button', name='上传技能', exact=True)).to_have_count(0)
        await self.page.get_by_role('button', name='深度研究', exact=True).click()
        dialog = self.page.locator('.skill-detail-modal[role="dialog"]')
        await expect(dialog.get_by_role('heading', name='已发布的操作说明', exact=True)).to_be_visible()
        await expect(dialog.get_by_role('region', name='技能内容')).to_contain_text('逐项核对引用。')
        await expect(dialog.get_by_role('button', name='下架平台技能', exact=True)).to_be_visible()
        await expect(dialog.get_by_role('button', name='更多技能操作')).to_have_count(0)
        await expect(dialog.get_by_role('switch')).to_have_count(0)
        self.assertEqual(self.reads[0], 'platform')

    async def test_search_debounces_clears_and_restores_each_tab_filters(self):
        self.items.append({**self.published, 'id': 'published-2', 'slug': 'platform.notes',
                           'name': '会议纪要', 'description': '归纳会议', 'status': 'disabled'})
        await self.page.goto(self.origin + '/skills')
        search = self.page.get_by_role('textbox', name='搜索技能', exact=True)
        results = self.page.locator('.skill-item')
        await expect(results).to_have_count(2)
        async with self.page.expect_request(
            lambda request: parse_qs(urlparse(request.url).query).get('search') == ['纪要']
        ):
            await search.fill('纪要')
        await expect(results).to_have_count(1)
        await expect(results.first).to_contain_text('会议纪要')
        await self.page.locator('.skill-controls .ant-select-selector').click()
        await self.page.locator('.ant-select-item-option').filter(has_text='已停用').click()

        await self.page.get_by_role('tab', name='我的技能').click()
        await expect(search).to_have_value('')
        await expect(results.first).to_contain_text('团队笔记')
        await search.fill('团队')
        await self.page.get_by_role('tab', name='平台技能').click()
        await expect(search).to_have_value('纪要')
        await expect(results.first).to_contain_text('会议纪要')
        await self.page.locator('.skill-controls .ant-input-clear-icon').click()
        await expect(search).to_have_value('')
        await expect(results).to_have_count(1)
        await self.page.get_by_role('tab', name='我的技能').click()
        await expect(search).to_have_value('团队')

    async def test_my_tab_upload_installs_only_in_my_list(self):
        self.items = [self.published]
        await self.page.goto(self.origin + '/skills')
        await self.page.get_by_role('tab', name='我的技能', exact=True).click()
        await expect(self.page.get_by_text('暂无个人技能', exact=True)).to_be_visible()
        await self.page.get_by_role('button', name='上传技能', exact=True).click()
        dialog = self.page.get_by_role('dialog')
        await dialog.locator('input[type=file]').set_input_files({
            'name': 'team-notes.zip', 'mimeType': 'application/zip', 'buffer': b'fixture package bytes'})
        await dialog.get_by_role('button', name='解析技能', exact=True).click()
        await expect(dialog.get_by_text('团队笔记', exact=True)).to_be_visible()
        await dialog.get_by_role('button', name='确认安装', exact=True).click()
        await expect(dialog).not_to_be_visible()
        await expect(self.page.locator('.skill-item')).to_contain_text('团队笔记')
        self.assertEqual(self.uploads, [b'fixture package bytes'])
        self.assertEqual(self.confirms, 1)
        await self.page.get_by_role('tab', name='平台技能', exact=True).click()
        await expect(self.page.locator('.skill-item')).to_contain_text('深度研究')
        await expect(self.page.locator('.skill-item')).not_to_contain_text('团队笔记')

    async def test_skill_card_publication_and_withdrawal_with_newer_draft(self):
        self.items = [self.personal]
        await self.page.goto(self.origin + '/skills')
        await expect(self.page.get_by_text('暂无平台技能', exact=True)).to_be_visible()
        await self.page.get_by_role('tab', name='我的技能', exact=True).click()
        market = self.page.get_by_role('tab', name='平台技能', exact=True)
        mine = self.page.get_by_role('tab', name='我的技能', exact=True)
        card = self.page.locator('.skill-item').filter(has_text='团队笔记')
        actions = card.get_by_role('button', name='更多操作', exact=True)
        confirmation = self.page.locator('.ant-modal-confirm')
        confirm = confirmation.get_by_role('button', name=re.compile(r'^确\s*定$'))

        await actions.click()
        await self.page.get_by_role('menuitem', name='申请上架', exact=True).click()
        dialog = self.page.get_by_role('dialog', name='申请上架', exact=True)
        submit = dialog.get_by_role('button', name='提交申请', exact=True)
        await expect(submit).to_be_disabled()
        await dialog.get_by_label('申请理由').fill('团队共用')
        await submit.click()
        history = self.page.locator('.ant-drawer-open').filter(has=self.page.get_by_text('我的上架申请', exact=True))
        await expect(history).to_be_visible()
        await expect(history.get_by_role('button', name=re.compile('团队笔记.*待审批'))).to_be_visible()
        await history.get_by_role('button', name='Close', exact=True).click()
        await expect(card).not_to_contain_text('已上架')

        await self.page.get_by_role('button', name='上架管理', exact=True).click()
        await self.page.get_by_role('menuitem', name='上架审批', exact=True).click()
        review = self.page.locator('.ant-drawer-open').filter(has=self.page.get_by_text('上架审批', exact=True))
        await review.get_by_role('button', name=re.compile('团队笔记.*待审批')).click()
        await expect(review.get_by_label('送审技能正文')).to_have_text('# 送审技能说明')
        await expect(review.get_by_role('link', name='下载送审技能包')).to_have_attribute(
            'href', '/api/skills/platform/applications/application-1/package'
        )
        await expect(review.get_by_role('button', name=re.compile(r'^驳\s*回$'))).to_be_disabled()
        await review.get_by_role('button', name='批准上架', exact=True).click()
        approved = review.get_by_role('button', name=re.compile('团队笔记.*已通过'))
        await expect(approved).to_contain_text('审批人 审批员（reviewer）')
        await expect(approved.get_by_text('审批于', exact=False)).to_have_attribute(
            'datetime', '2026-10-23T01:00:00Z'
        )
        await review.get_by_role('button', name='Close', exact=True).click()
        await expect(card).to_contain_text('已上架')
        await market.click()
        await actions.click()
        await expect(self.page.get_by_role('menuitem', name='下架平台技能', exact=True)).to_be_visible()

        self.personal.update(revision_id='revision-2', version=3)
        await mine.click()
        await actions.click()
        await expect(self.page.get_by_role('menuitem', name='申请更新上架版本', exact=True)).to_be_visible()
        await self.page.get_by_role('menuitem', name='下架平台技能', exact=True).click()
        await expect(confirmation).to_contain_text('确认下架平台技能「团队笔记」？')
        await confirm.click()
        await expect(card).not_to_contain_text('已上架')
        self.assertEqual(self.publication_requests, [
            ('PUT', {'expected_version': 1, 'reason': '团队共用'}),
            ('DELETE', {'expected_revision_id': 'revision-1'}),
        ])
        await market.click()
        await expect(self.page.get_by_text('暂无平台技能', exact=True)).to_be_visible()
        await expect(card).to_have_count(0)

    async def test_rejected_application_shows_the_reviewer_in_personal_history(self):
        self.applications = [{
            'id': 'application-1', 'name': self.personal['name'], 'owner_name': '',
            'package_version': self.personal['package_version'], 'reason': '团队共用',
            'status': 'rejected', 'review_note': '请补充使用说明', 'reviewer_name': '审批员',
            'reviewed_at': '2026-10-23T01:00:00Z',
        }]
        await self.page.goto(self.origin + '/skills?tab=mine&applications=mine')
        history = self.page.locator('.ant-drawer-open').filter(
            has=self.page.get_by_text('我的上架申请', exact=True)
        )
        row = history.get_by_role('button', name=re.compile('团队笔记.*已驳回'))
        await expect(row).to_contain_text('驳回人 审批员')
        await expect(row.get_by_text('驳回于', exact=False)).to_have_attribute(
            'datetime', '2026-10-23T01:00:00Z'
        )
        await row.click()
        await expect(history.get_by_text('驳回原因', exact=True)).to_be_visible()
        await expect(history.get_by_text('请补充使用说明', exact=True)).to_be_visible()

    async def test_multifile_skill_can_be_submitted_from_detail(self):
        self.personal['file_count'] = 3
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        await self.page.goto(self.origin + '/skills?tab=mine')
        actions = self.page.get_by_role('button', name='更多操作', exact=True)
        await actions.click()
        await expect(self.page.get_by_role('menuitem', name='申请上架', exact=True)).to_be_enabled()
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
        await actions.click()

        await self.page.get_by_role('button', name='团队笔记', exact=True).click()
        await self.page.get_by_role('dialog').get_by_role('button', name='申请上架', exact=True).click()
        application = self.page.get_by_role('dialog', name='申请上架', exact=True)
        await expect(application.get_by_text('审批通过后，脚本和资源将随当前版本一起上架。')).to_be_visible()
        await application.get_by_label('申请理由').fill('共享纪要脚本')
        await application.get_by_role('button', name='提交申请', exact=True).click()
        history = self.page.locator('.ant-drawer-open').filter(has=self.page.get_by_text('我的上架申请', exact=True))
        await expect(history.get_by_role('button', name=re.compile('团队笔记.*待审批'))).to_be_visible()
        self.assertEqual(self.publication_requests, [('PUT', {'expected_version': 1, 'reason': '共享纪要脚本'})])

    async def test_role_publish_controls_are_available_only_on_personal_cards(self):
        self.member_permissions = ['platform:skills:enabled', 'platform:skills:read', 'platform:skills:use']
        await self.page.goto(self.origin + '/skills?tab=mine')
        card = self.page.locator('.skill-item').filter(has_text='团队笔记')
        actions = card.get_by_role('button', name='更多操作', exact=True)
        await expect(card).to_be_visible()
        await expect(actions).to_have_count(0)

        self.member_permissions.append('platform:skills:platform_publish')
        await self.page.reload()
        await actions.click()
        await self.page.get_by_role('menuitem', name='申请上架', exact=True).click()
        dialog = self.page.get_by_role('dialog', name='申请上架', exact=True)
        await dialog.get_by_label('申请理由').fill('共享资料')
        await dialog.get_by_role('button', name='提交申请', exact=True).click()
        history = self.page.locator('.ant-drawer-open').filter(has=self.page.get_by_text('我的上架申请', exact=True))
        await history.get_by_role('button', name=re.compile('团队笔记.*待审批')).click()
        await history.get_by_role('button', name='撤回申请', exact=True).click()
        await expect(history.get_by_role('button', name=re.compile('团队笔记.*已撤回'))).to_be_visible()
        await history.get_by_role('button', name='Close', exact=True).click()
        await expect(self.page.get_by_role('button', name='上架审批', exact=True)).to_have_count(0)

        await self.page.get_by_role('tab', name='平台技能', exact=True).click()
        await expect(self.page.get_by_role('button', name='深度研究', exact=True)).to_be_visible()
        await expect(self.page.locator('.skill-item').get_by_role('button', name='更多操作', exact=True)).to_have_count(0)

    async def test_late_market_refresh_cannot_replace_my_tab(self):
        started, release = asyncio.Event(), asyncio.Event()
        await self.page.goto(self.origin + '/skills')
        await expect(self.page.locator('.skill-item')).to_contain_text('深度研究')
        async def held(route):
            if parse_qs(urlparse(route.request.url).query).get('source') == ['platform']:
                started.set()
                await release.wait()
                with contextlib.suppress(Exception):
                    await self.respond(route)
            else:
                await self.respond(route)
        await self.page.route(self.origin + '/api/skills?*', held)
        try:
            await self.page.get_by_role('button', name='刷新技能', exact=True).click()
            await asyncio.wait_for(started.wait(), timeout=5)
            await self.page.get_by_role('tab', name='我的技能', exact=True).click()
            await expect(self.page.locator('.skill-item')).to_contain_text('团队笔记')
            release.set()
            await self.page.wait_for_timeout(100)
            await expect(self.page.get_by_role('tab', name='我的技能', exact=True)).to_have_attribute('aria-selected', 'true')
            await expect(self.page.locator('.skill-item')).not_to_contain_text('深度研究')
        finally:
            release.set()

    async def test_upload_shortcut_selects_my_tab(self):
        await self.page.goto(self.origin + '/skills?action=upload')
        await expect(self.page.get_by_role('tab', name='我的技能', exact=True)).to_have_attribute('aria-selected', 'true')
        await expect(self.page.get_by_role('dialog', name='上传技能', exact=True)).to_be_visible()
        await expect(self.page).to_have_url(self.origin + '/skills?tab=mine')

    async def test_tabs_and_upload_fit_mobile(self):
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        await self.page.goto(self.origin + '/skills')
        await expect(self.page.locator('.skill-item')).to_contain_text('深度研究')
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
        await self.page.get_by_role('tab', name='我的技能', exact=True).click()
        await expect(self.page.locator('.skill-item')).to_contain_text('团队笔记')
        await expect(self.page.get_by_role('button', name='上传技能', exact=True)).to_be_visible()
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
