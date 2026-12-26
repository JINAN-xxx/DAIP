"""Generate the three getting-started screenshots using a synthetic chat."""

import asyncio

from chat_files_regressions import ChatFilesUIRegressions
from files_regressions import FILE
from guide_capture import OUTPUT, bounds, capture
from permission_fixture import granted_permissions
from playwright.async_api import expect

PROMPT = '请将会议记录整理成待办表，列出任务、负责人和截止日期。未明确的内容写“待确认”。'
ANSWER = """根据会议记录，有三项待办，其中一项还需确认。

| 任务 | 负责人 | 截止日期 |
| --- | --- | --- |
| 整理用户反馈 | 林晓 | 6 月 12 日 |
| 提交首页设计稿 | 陈然 | 6 月 14 日 |
| 核对帮助文档 | 待确认 | 待确认 |"""


async def run():
    demo = ChatFilesUIRegressions()
    await demo.asyncSetUp()
    try:
        page = demo.page
        await page.set_viewport_size({'width': 1120, 'height': 608})
        sample = OUTPUT / '项目周会记录.txt'
        demo.conversation['title'] = '整理项目周会记录'
        await page.route(
            '**/api/auth/me',
            lambda r: r.fulfill(
                json={
                    'id': 'user-1',
                    'username': '林晓',
                    'is_admin': False,
                    'permissions': granted_permissions(
                        'platform:chat:use',
                        'platform:agents:use',
                        'platform:work:use',
                        'platform:knowledge:read',
                        'platform:skills:read',
                    ),
                }
            ),
        )
        await page.route('**/api/runs/unread', lambda r: r.fulfill(json={'chat': [], 'work': []}))
        await page.route(
            '**/api/chat/attachments*',
            lambda r: r.fulfill(
                status=201,
                json={
                    **FILE,
                    'id': 'upload-1',
                    'original_filename': sample.name,
                    'size': sample.stat().st_size,
                },
            ),
        )
        await page.goto(demo.origin + '/chat')
        composer = page.get_by_role('textbox', name='消息内容')
        await expect(composer).to_be_visible()
        select = page.locator('.model-select .ant-select-selector')
        await expect(select).to_contain_text('日常助手')
        await capture(page, 'chat-model', select, step=1, pin='tl')
        await page.set_viewport_size({'width': 1060, 'height': 730})
        upload = page.get_by_role('button', name='添加附件或技能', exact=True)
        await upload.click()
        async with page.expect_file_chooser() as chooser:
            await page.get_by_role('button', name='添加附件', exact=True).click()
        await (await chooser.value).set_files(sample)
        await expect(page.locator('.queued-file')).to_contain_text(sample.name)
        await composer.fill(PROMPT)
        await composer.blur()
        await page.get_by_role('button', name='小助手', exact=True).press('Shift+ArrowUp')
        await page.mouse.move(0, 0)
        send = page.get_by_role('button', name='发送消息', exact=True)
        await expect(send).to_be_enabled()
        await capture(page, 'chat-file', upload, step=2, crop=(226, 444, 833, 286), pin='tr')
        await page.route(
            '**/api/chat/conversations/c1/messages*',
            lambda r: r.fulfill(
                json=[
                    {
                        'id': 'question',
                        'role': 'user',
                        'content': PROMPT,
                        'run_id': 'done',
                        'created_at': '2026-06-10T06:00:00Z',
                        'attachments': [
                            {
                                'file_id': 'upload-1',
                                'original_filename': sample.name,
                                'mime': 'text/plain',
                                'size': sample.stat().st_size,
                                'sha256': 'a' * 64,
                                'artifact_file_id': None,
                                'parser_version': None,
                            }
                        ],
                    },
                    {
                        'id': 'answer',
                        'role': 'assistant',
                        'content': ANSWER,
                        'run_id': 'done',
                        'created_at': '2026-06-10T06:00:09Z',
                    },
                ]
            ),
        )
        await page.set_viewport_size({'width': 1200, 'height': 1080})
        await page.reload()
        await demo.select_conversation(demo.conversation['title'])
        table = page.locator('.ai-message-content table')
        await expect(table).to_contain_text('待确认')
        await page.get_by_role('button', name='小助手', exact=True).press('ArrowLeft')
        await page.mouse.move(0, 0)
        await page.wait_for_timeout(400)
        x, y, width, height = await bounds(table)
        await capture(
            page,
            'chat-result',
            table.locator('tr').last,
            step=3,
            crop=(x - 32, y - 100, width + 64, height + 151),
            pin='tr',
        )
    finally:
        await demo.asyncTearDown()


if __name__ == '__main__':
    asyncio.run(run())
