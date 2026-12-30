from permission_fixture import granted_permissions
"""Usage layouts preserve precise balances, permissions and unknown consumption."""

import asyncio
import re
import unittest
from urllib.parse import parse_qs, urlparse

from playwright.async_api import expect

from billing_regressions import BillingRegressions


class UsageLayoutRegressions(BillingRegressions):
    def usage_page(self, query):
        page = int(query['page'][0])
        source = query.get('source', [''])[0]
        rows = [
            dict(id=str(i), run_id=f'usage-{i}', model_id='model-1',
                 created_at='2026-12-01T00:00:00Z', status='known',
                 source='chat' if i <= 20 else 'agent_chat',
                 input_tokens=1, output_tokens=2, charged_tokens=3)
            for i in range(1, 46)
        ]
        if source:
            rows = [row for row in rows if row['source'] == source]
        return dict(used_tokens=135, reserved_tokens=0, records=rows[(page - 1) * 20:page * 20],
                    total=len(rows), page=page, page_size=20)

    async def change_source(self, label):
        await self.page.locator('.ledger-filters .ant-select').first.click()
        await self.page.locator('.ant-select-dropdown:visible').get_by_text(label, exact=True).click()

    async def test_token_usage_failed_query_never_relabels_prior_results(self):
        requests = []

        async def respond(route):
            query = parse_qs(urlparse(route.request.url).query)
            requests.append((query['page'][0], query.get('source', [''])[0]))
            if len(requests) in (2, 4):
                return await route.fulfill(status=503, json={'error': {'code': 'unavailable', 'message': '查询失败'}})
            await route.fulfill(json=self.usage_page(query))

        await self.page.route('**/api/usage?*', respond)
        await self.page.goto(self.origin + '/usage?tab=history')
        records = self.page.locator('.token-desktop-records .token-run-id')
        retry = self.page.locator('.token-ledger').get_by_role('button', name='重试', exact=True)
        await expect(records.first).to_have_text('usage-1')
        await self.page.locator('.ant-pagination-item-2').click()
        await expect(retry).to_be_visible()
        await expect(records).to_have_count(0)
        await expect(self.page.locator('.token-summary')).to_have_count(0)
        await retry.click()
        await expect(records.first).to_have_text('usage-21')
        await self.change_source('助手对话')
        await expect(retry).to_be_visible()
        await expect(records).to_have_count(0)
        await expect(self.page.locator('.ledger-filters')).not_to_contain_text('共 45 条')
        await expect(self.page.locator('.ledger-filters')).to_contain_text('助手对话')
        await retry.click()
        await expect(self.page.locator('.ledger-filters')).to_contain_text('共 25 条')
        await expect(records.first).to_have_text('usage-21')
        self.assertEqual(requests, [('1', ''), ('2', ''), ('2', ''), ('1', 'agent_chat'), ('1', 'agent_chat')])

    async def test_token_usage_late_response_cannot_replace_active_filter(self):
        pending, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def respond(route):
            query = parse_qs(urlparse(route.request.url).query)
            if query['page'] == ['2']:
                pending.set()
                await release.wait()
                try:
                    await route.fulfill(json=self.usage_page(query))
                finally:
                    finished.set()
                return
            await route.fulfill(json=self.usage_page(query))

        await self.page.route('**/api/usage?*', respond)
        await self.page.goto(self.origin + '/usage?tab=history')
        records = self.page.locator('.token-desktop-records .token-run-id')
        await expect(records.first).to_have_text('usage-1')
        await self.page.locator('.ant-pagination-item-2').click()
        try:
            await asyncio.wait_for(pending.wait(), 5)
            await expect(records).to_have_count(0)
            await self.change_source('对话')
            await expect(self.page.locator('.ledger-filters')).to_contain_text('共 20 条')
        finally:
            release.set()
        await asyncio.wait_for(finished.wait(), 5)
        await expect(self.page.locator('.ledger-filters')).to_contain_text('共 20 条')
        await expect(records.first).to_have_text('usage-1')
        await expect(records.last).to_have_text('usage-20')

    async def test_mobile_account_actions_and_rounded_balance_remain_available(self):
        self.account.update(available_points='0.000000000000000001')
        await self.page.set_viewport_size({'width': 320, 'height': 844})
        await self.page.goto(self.origin + '/usage')
        await expect(self.page.locator('.available-points')).to_have_text('0.00')
        await expect(self.page.get_by_role('heading', level=1)).to_have_count(1)
        await self.page.get_by_role('tab', name='用户积分', exact=True).click()
        card = self.page.locator('.account-mobile')
        await expect(card).to_be_visible()
        await expect(card).to_contain_text('0.00')
        await card.get_by_role('button', name='发放', exact=True).click()
        dialog = self.page.get_by_role('dialog', name='发放积分', exact=True)
        await expect(dialog).to_contain_text('积分管理员')
        await dialog.get_by_role('button', name=re.compile(r'^取\s*消$')).click()
        await card.get_by_role('button', name='明细', exact=True).click()
        await expect(self.page.locator('.ant-drawer-open')).to_be_visible()
        self.assertEqual(self.adjustments, [])
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))

    async def test_mobile_unknown_consumption_does_not_become_zero(self):
        self.user['permissions'] = granted_permissions('platform:usage:read')
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        await self.page.goto(self.origin + '/usage')
        card = self.page.locator('.credit-mobile-list .credit-usage-card')
        await expect(card).to_be_visible()
        await expect(card).to_contain_text('待核对，预占保留')
        await expect(card).to_contain_text('0.60 积分')
        await expect(card.get_by_role('button', name='核对', exact=True)).to_have_count(0)
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))

    async def test_readonly_mobile_accounts_do_not_expose_mutations(self):
        self.user['permissions'] = granted_permissions('platform:usage:read', 'ai:credits:read')
        await self.page.set_viewport_size({'width': 320, 'height': 844})
        await self.page.goto(self.origin + '/usage')
        await self.page.get_by_role('tab', name='用户积分', exact=True).click()
        card = self.page.locator('.account-mobile')
        await expect(card).to_be_visible()
        for label in ['发放', '回收', '暂停', '恢复']:
            await expect(card.get_by_role('button', name=label, exact=True)).to_have_count(0)
        await card.get_by_role('button', name='明细', exact=True).click()
        await expect(self.page.locator('.ant-drawer-open').get_by_role('button', name='核对', exact=True)).to_have_count(0)
        self.assertEqual(self.posts, [])

    async def test_mobile_records_scroll_without_losing_top_level_tabs(self):
        await self.page.set_viewport_size({'width': 320, 'height': 844})
        await self.page.goto(self.origin + '/usage')
        card = self.page.locator('.credit-mobile-list .credit-usage-card')
        await expect(card).to_be_visible()
        tabs = self.page.locator('.usage-tabs > .ant-tabs-nav')
        before = await tabs.bounding_box()
        await card.scroll_into_view_if_needed()
        await expect(card).to_be_in_viewport()
        after = await tabs.bounding_box()
        self.assertAlmostEqual(before['y'], after['y'], delta=.5)
        await self.page.get_by_role('tab', name='用户积分', exact=True).click()
        await expect(self.page.locator('.account-mobile')).to_be_visible()

    async def test_waived_failure_is_explicit_and_keeps_provider_usage_unknown(self):
        self.usage.update(status='settled', charged_points='0', failure_waived=True)
        self.account.update(reserved_points='0', available_points='99.8')
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        await self.page.goto(self.origin + '/usage')
        card = self.page.locator('.credit-mobile-list .credit-usage-card')
        await expect(card).to_be_visible()
        await expect(card).to_contain_text('异常免计')
        await expect(card).to_contain_text('未提供')
        await expect(card.get_by_role('button', name='核对', exact=True)).to_have_count(0)
        await expect(self.page.locator('.reserved-points')).to_have_text('0.00')


def load_tests(loader, _tests, _pattern):
    return unittest.TestSuite(UsageLayoutRegressions(name)
                              for name in loader.getTestCaseNames(UsageLayoutRegressions)
                              if name in UsageLayoutRegressions.__dict__)


if __name__ == '__main__':
    unittest.main(verbosity=2)
