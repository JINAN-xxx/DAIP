"""Capture the work and plaza chat tutorials with the isolated browser fixtures."""

import asyncio
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from assistant_conversation_regressions import AssistantConversationRegressions
from guide_capture import OUTPUT, bounds, capture
from knowledge import FILENAME, LIBRARY, PASSAGE
from permission_fixture import granted_permissions
from playwright.async_api import expect
from work_regressions import WorkUIRegressions

GOAL = '对比 10 月和 11 月的销售报表，按区域汇总变化，导出差异清单。'
REPORTS = [
    ('10月销售报表.csv', '区域,销售额（元）\n华东,42000\n华北,31000\n华西,18000\n'),
    ('11月销售报表.csv', '区域,销售额（元）\n华东,48000\n华北,29000\n华西,18000\n'),
]
OUTPUT_NAME = '销售差异清单.csv'
OUTPUT_CSV = '区域,10月销售额,11月销售额,差额\n华东,42000,48000,6000\n华北,31000,29000,-2000\n'
ASSISTANT = '差旅报销助手'
WELCOME = f'我可以帮你查阅《{LIBRARY}》，核对报销凭证和提交时限。'
QUESTION = '差旅报销需要哪些凭证？出差后多久内要提交？'
SOURCE = {
    'citation_only': True,
    'chunk_id': 'travel-clause',
    'document_id': 'travel-document',
    'title': FILENAME,
    'content': PASSAGE,
}


class SalesDemo(WorkUIRegressions):
    async def respond(self, route):
        path = urlparse(route.request.url).path
        if path == '/api/work/tasks/task-1/runs' and route.request.method == 'POST':
            result = self.artifact('sales', OUTPUT_NAME, 1)
            result.update(mime='text/csv', size=len(OUTPUT_CSV.encode()), preview_file_id=None)
            self.task['artifacts'] = [result]
            # Use the same run as the reply so its execution history is visible in the guide.
            start = datetime(2026, 11, 17, 12, tzinfo=timezone.utc)
            steps = [
                ('model', 'agent', '分析与规划'),
                ('tool', 'read_document', '读取 10 月销售报表'),
                ('tool', 'read_document', '读取 11 月销售报表'),
                ('model', 'agent', '分析与规划'),
                ('approval', 'tool_approval', '操作确认'),
                ('tool', 'run_python', '按区域汇总销售额'),
                ('tool', 'publish_outputs', '生成销售差异清单'),
                ('model', 'agent', '组织答复'),
            ]
            self.task['steps'] = [
                {
                    'id': f'sales-{index}',
                    'run_id': self.run['id'],
                    'action_id': f'step-{index}',
                    'kind': kind,
                    'name': name,
                    'status': 'completed' if kind == 'approval' else 'succeeded',
                    'summary': summary,
                    'details': {},
                    'result': {'scope': 'sandbox_turn', 'decisions': {'demo': 'approve'}} if kind == 'approval' else {},
                    'created_at': (start + timedelta(seconds=index)).isoformat(),
                    'updated_at': (start + timedelta(seconds=index + 1)).isoformat(),
                }
                for index, (kind, name, summary) in enumerate(steps)
            ]
            self.run['text'] = (
                '11 月销售额合计 **95,000 元**，比 10 月增加 **4,000 元**。\n\n'
                '华东增加 6,000 元，华北减少 2,000 元，华西持平。'
                '差异清单已列出销售额发生变化的两个区域。'
            )
        if path == '/api/work/tasks/task-1/artifacts/sales/download':
            return await route.fulfill(body=OUTPUT_CSV, content_type='text/csv')
        return await super().respond(route)


class TravelDemo(AssistantConversationRegressions):
    async def respond(self, route):
        path = urlparse(route.request.url).path
        if path == '/api/agents/plaza':
            items = [
                {
                    'id': 'assistant-1',
                    'name': ASSISTANT,
                    'welcome_message': WELCOME,
                    'description': '核对差旅报销凭证，查询申请时限。',
                },
                {
                    'id': 'assistant-2',
                    'name': '会议纪要助手',
                    'welcome_message': '',
                    'description': '整理会议结论，提取负责人和待办事项。',
                },
                {
                    'id': 'assistant-3',
                    'name': '入职指南助手',
                    'welcome_message': '',
                    'description': '查询入职材料、账号开通和设备领用流程。',
                },
            ]
            return await route.fulfill(json={'items': items, 'total': len(items)})
        if path == '/api/agents/plaza/assistant-1':
            return await route.fulfill(
                json={
                    'id': 'assistant-1',
                    'name': ASSISTANT,
                    'description': self.config['description'],
                    'welcome_message': WELCOME,
                }
            )
        return await super().respond(route)

    def session(self, identifier):
        return {**super().session(identifier), 'name': ASSISTANT, 'description': self.config['description']}

    def preparation_info(self, pid):
        info = super().preparation_info(pid)
        for turn in self.turns[info['resource_id']]:
            turn.update(agent_name=ASSISTANT, sources=[SOURCE])
        return {**info, 'hits': [SOURCE]}

    def snapshot(self, run_id, cid):
        reply = super().snapshot(run_id, cid)
        reply['text'] = (
            '请准备 **差旅审批单、交通票据和住宿发票**。\n\n出差结束后，请在 **10 个工作日内** 提交报销申请。[1]'
        )
        return reply


async def prepare(demo, height):
    page = demo.page
    await page.set_viewport_size({'width': 1280, 'height': height})
    await page.route(
        '**/api/auth/me',
        lambda route: route.fulfill(
            json={
                'id': 'user-1',
                'username': '林晓',
                'is_admin': False,
                'permissions': granted_permissions(
                    'platform:overview:read',
                    'platform:chat:use',
                    'platform:agents:use',
                    'platform:work:create',
                    'platform:work:update',
                    'platform:work:use',
                    'platform:work:execute_code',
                    'platform:knowledge:query',
                    'platform:skills:use',
                ),
            }
        ),
    )
    await page.route('**/api/runs/unread', lambda route: route.fulfill(json={'chat': [], 'work': []}))
    return page


async def dock_assistant(page):
    await page.get_by_role('button', name='小助手', exact=True).click()
    await page.get_by_role('button', name='贴边收起小助手').click()
    await page.mouse.move(0, 0)


async def work_steps(demo):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    files = []
    for name, data in REPORTS:
        path = OUTPUT / name
        path.write_text(data, encoding='utf-8-sig')
        files.append(path)
    page = await prepare(demo, 580)
    demo.options['models'][0]['name'] = '日常助手'
    await page.goto(demo.origin + '/work')
    await dock_assistant(page)
    add = page.get_by_role('button', name='添加附件或技能', exact=True)
    await expect(add).to_be_enabled()
    await capture(page, 'work-upload', add, step=1, crop=(252, 140, 998, 440))
    await add.click()
    async with page.expect_file_chooser() as chooser:
        await page.get_by_role('button', name='添加附件', exact=True).click()
    await (await chooser.value).set_files(files)
    await expect(page.locator('.work-composer .attachment-card')).to_have_count(2)
    await page.get_by_role('textbox', name='工作消息').fill(GOAL)
    send = page.get_by_role('button', name='发送', exact=True)
    await expect(send).to_be_enabled()
    await page.get_by_role('textbox', name='工作消息').blur()
    await page.mouse.move(0, 0)
    await capture(page, 'work-send', send, step=2, crop=(252, 339, 998, 241))
    await page.set_viewport_size({'width': 1280, 'height': 900})
    await send.click()
    download = page.get_by_role('button', name='下载 ' + OUTPUT_NAME, exact=True)
    await expect(download).to_be_enabled()
    await expect(page.locator('.work-progress__toggle')).to_contain_text('8 步')
    await page.mouse.move(0, 0)
    cards = page.locator('.work-message.user .attachment-card')
    await expect(cards).to_have_count(2)
    _, top, _, _ = await bounds(cards.first)
    _, reply_top, _, height = await bounds(page.locator('.work-message.assistant'))
    await capture(
        page,
        'work-result',
        download,
        step=3,
        crop=(263, top - 20, 978, reply_top + height - top + 32),
    )
    async with page.expect_download() as transfer:
        await download.click()
    file = await transfer.value
    assert file.suggested_filename == OUTPUT_NAME
    assert (await file.path()).read_bytes() == OUTPUT_CSV.encode()
    assert demo.uploads == [(path.name, path.read_bytes()) for path in files]
    assert len(demo.runs) == 1 and demo.runs[0]['message'] == GOAL


async def assistant_steps(demo):
    page = await prepare(demo, 800)
    demo.config.update(name=ASSISTANT, description='查阅团队差旅报销制度', welcome_message=WELCOME)
    demo.knowledge_mode = True
    demo.preparation_state = 'admitted'
    await page.goto(demo.origin + '/agents')
    await dock_assistant(page)
    use = page.get_by_role('button', name='使用' + ASSISTANT, exact=True)
    await capture(page, 'assistant-open', use, step=1, crop=(226, 62, 1054, 318))
    await use.click()
    await page.set_viewport_size({'width': 1280, 'height': 406})
    await expect(page.locator('.assistant-chat__welcome')).to_contain_text(WELCOME)
    await page.get_by_role('textbox', name='发送给助手的消息').fill(QUESTION)
    send = page.get_by_role('button', name='发送', exact=True)
    await expect(send).to_be_enabled()
    await page.get_by_role('textbox', name='发送给助手的消息').blur()
    await page.mouse.move(0, 0)
    await capture(page, 'assistant-ask', send, step=2, crop=(232, 61, 1019, 345))
    await page.set_viewport_size({'width': 1280, 'height': 910})
    await send.click()
    reply = page.locator('.assistant-chat__reply:not(.assistant-chat__pending)')
    await reply.locator('.knowledge-sources > summary').click()
    await reply.locator('.knowledge-sources__fragments > summary').click()
    await expect(reply).to_contain_text(SOURCE['content'])
    await page.mouse.move(0, 0)
    source = reply.get_by_role('button', name='查看来源：' + SOURCE['title'])
    x, y, width, height = await bounds(source)
    await capture(
        page,
        'assistant-source',
        (x, y, width + 18, height),
        step=3,
        crop=(263, 242, 978, 477),
        pin='tr',
    )
    await source.click()
    await expect(page.get_by_role('dialog')).to_contain_text(SOURCE['content'])
    assert len(demo.submissions) == 1 and demo.submissions[0]['message'] == QUESTION


async def run():
    for demo, steps in ((SalesDemo(), work_steps), (TravelDemo(), assistant_steps)):
        await demo.asyncSetUp()
        try:
            await steps(demo)
        finally:
            await demo.asyncTearDown()


if __name__ == '__main__':
    asyncio.run(run())
