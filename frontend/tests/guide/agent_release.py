"""Capture assistant debugging, opt-in knowledge sharing, and independent plaza review."""

import asyncio
import re
from urllib.parse import urlparse

from agent_editor import LIBRARY_ID, MODEL_NAME, EditorDemo
from developer_regressions import DeveloperBoundary
from guide_capture import bounds, capture
from knowledge import FILENAME, LIBRARY, PASSAGE
from permission_fixture import granted_permissions
from playwright.async_api import expect
from tasks import ASSISTANT, QUESTION, WELCOME, dock_assistant

DEPARTMENT = {'id': 'finance', 'name': '财务部'}
REASON = '供财务部同事核对差旅报销凭证和提交时限，便于统一答复。'
STAMP = '2026-12-10T01:30:00Z'


class ReleaseDemo(EditorDemo):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.base.update(document_policy='library')
        self.application = None
        self.run.update(
            status='completed',
            reasoning='',
            created_at=STAMP,
            text='请准备 **差旅审批单、交通票据和住宿发票**。\n\n出差结束后 **10 个工作日内** 提交申请。[1]',
            usage={'input_tokens': 135, 'output_tokens': 38, 'status': 'known'},
        )

    async def respond(self, route):
        path = urlparse(route.request.url).path
        if path == '/api/agents/agent-1/preview':
            self.previews.append(route.request.post_data_json)
            source = {
                'chunk_id': 'travel-clause',
                'document_id': 'travel-document',
                'file_id': 'travel-file',
                'knowledge_base_id': LIBRARY_ID,
                'source_id': 'travel-source',
                'index_revision': 'revision-1',
                'title': FILENAME,
                'content': PASSAGE,
                'score': 0.92,
            }
            return await route.fulfill(
                status=202,
                json={
                    'kind': 'knowledge_preparation',
                    'id': 'preview-search',
                    'resource_type': 'agent_preview',
                    'resource_id': self.agent['id'],
                    'status': 'admitted',
                    'phase': 'admitted',
                    'error': None,
                    'run': self.run,
                    'hits': [source],
                    'created_at': STAMP,
                    'updated_at': STAMP,
                },
            )
        if path == '/api/knowledge/bases':
            return await route.fulfill(json=[self.base])
        if path == '/api/agents/plaza/departments':
            return await route.fulfill(json=[DEPARTMENT])
        if path == '/api/agents/agent-1/plaza' and route.request.method == 'PUT':
            body = route.request.post_data_json
            self.application = {
                'id': 'application-1',
                'agent_id': self.agent['id'],
                'agent_version': body['expected_version'],
                'config': {
                    **self.config,
                    **{key: body[key] for key in ('department_id', 'allow_knowledge', 'allow_source_display')},
                },
                'owner_name': '林晓',
                'model_name': MODEL_NAME,
                'knowledge_base_names': {LIBRARY_ID: LIBRARY},
                'status': 'pending',
                'reason': body['reason'],
                'review_note': '',
                'created_at': STAMP,
            }
            return await route.fulfill(json=self.application)
        if path == '/api/agents/plaza/applications':
            return await route.fulfill(json=[self.application])
        return await super().respond(route)


async def debug_and_enable(demo):
    page = demo.page
    await page.set_viewport_size({'width': 1232, 'height': 930})
    await page.goto(demo.origin + '/agents/agent-1')
    await dock_assistant(page)
    editor = page.locator('.agent-editor--page')
    await expect(editor.get_by_text('所有更改已保存', exact=True)).to_be_visible()
    await expect(editor.locator('.knowledge-policy')).to_contain_text('使用平台默认重排模型')
    preview = editor.locator('.agent-preview-panel')
    await preview.get_by_role('textbox', name='调试消息').fill(QUESTION)
    await preview.get_by_role('button', name='发送', exact=True).click()
    # Wait for the streaming Markdown renderer to finish resolving the citation.
    reply = preview.locator('.message-row.assistant').last
    await expect(reply).to_contain_text('提交申请。[1]')
    await expect(reply).not_to_contain_text(re.compile('提交申请。.*提交申请。', re.S))
    await preview.locator('.knowledge-sources > summary').click()
    await expect(preview).to_contain_text(FILENAME)
    assert demo.previews[0]['messages'] == [{'role': 'user', 'content': QUESTION}]
    enable = editor.get_by_role('button', name='启用', exact=True)
    await expect(enable).to_be_enabled()
    await page.mouse.move(0, 0)
    await capture(page, 'agent-debug', enable, step=6, crop=(234, 73, 993, 611), pin='tr')
    await enable.click()
    await expect(editor.get_by_role('button', name='停用', exact=True)).to_be_visible()
    assert demo.agent['status'] == 'enabled' and not demo.application
    await editor.get_by_role('button', name='返回智能助手列表').click()
    await expect(page.get_by_role('tab', name='我的助手')).to_have_attribute('aria-selected', 'true')


async def apply(demo):
    page = demo.page
    await demo.choose_agent_action('申请上架')
    dialog = page.get_by_role('dialog', name='申请上架')
    await expect(dialog).to_contain_text(LIBRARY)
    await dialog.locator('.ant-select').click()
    await page.locator('.ant-select-dropdown:visible').get_by_text(DEPARTMENT['name'], exact=True).click()
    await dialog.get_by_label('申请理由').fill(REASON)
    submit = dialog.get_by_role('button', name='申请上架', exact=True)
    await expect(submit).to_be_disabled()
    source = dialog.get_by_role('checkbox', name='允许展示来源')
    await expect(source).to_be_disabled()
    await dialog.get_by_role('checkbox', name='允许上述范围内的用户通过此助手检索这些知识库').check()
    await expect(submit).to_be_enabled()
    await expect(source).not_to_be_checked()
    await source.check()
    await page.mouse.move(0, 0)
    panel = dialog.locator('.ant-modal-content')
    labels = dialog.locator('.ant-checkbox-wrapper')
    x, y, width, _ = await bounds(labels.first)
    _, last_y, _, height = await bounds(labels.last)
    await capture(page, 'agent-publish', (x, y, width, last_y + height - y), step=7, crop=await bounds(panel), pin='tr')
    await submit.click()
    await expect(dialog).to_be_hidden()
    application = demo.application
    assert application['status'] == 'pending' and application['agent_version'] == demo.agent['version']
    config = application['config']
    assert config['department_id'] == DEPARTMENT['id'] and config['allow_source_display'] and config['allow_knowledge']
    await expect(page.get_by_role('button', name='上架审批')).to_have_count(0)
    await page.get_by_role('button', name='上架申请', exact=True).click()
    await page.get_by_role('button', name=re.compile(ASSISTANT + '.*待审批')).click()
    await expect(page.get_by_role('button', name='撤回申请')).to_be_enabled()
    return application


async def review(reviewer, application):
    page = reviewer.page
    decisions = []

    async def decide(route):
        body = route.request.post_data_json
        decisions.append(body)
        application.update(status='approved', reviewed_at='2026-12-10T02:00:00Z', reviewer_name='陈宁')
        await route.fulfill(json=application)

    await page.route(
        '**/api/auth/me',
        lambda route: route.fulfill(
            json={
                'id': 'reviewer-1',
                'username': '陈宁',
                'is_admin': False,
                'permissions': granted_permissions('platform:agents:plaza_review'),
            }
        ),
    )
    await page.route('**/api/agents/plaza/departments', lambda route: route.fulfill(json=[DEPARTMENT]))
    await page.route('**/api/agents/plaza/applications?review=true&*', lambda route: route.fulfill(json=[application]))
    await page.route('**/api/agents/plaza/applications/application-1/review', decide)
    await page.route('**/api/agents/plaza?*', lambda route: route.fulfill(json={'items': [], 'total': 0}))
    await page.goto(reviewer.origin + '/agents')
    await expect(page.get_by_role('button', name='上架申请', exact=True)).to_have_count(0)
    await page.get_by_role('button', name='上架审批', exact=True).click()
    await page.get_by_role('button', name=re.compile(ASSISTANT + '.*待审批')).click()
    drawer = page.locator('.workspace-drawer .ant-drawer-content')
    await expect(drawer).to_contain_text(LIBRARY)
    await expect(drawer).to_contain_text(MODEL_NAME)
    await expect(drawer.locator('.ant-select-selection-item')).to_have_text(DEPARTMENT['name'])
    await expect(drawer).to_contain_text('展示文档名和引用片段')
    approve = drawer.get_by_role('button', name='批准上架', exact=True)
    await expect(approve).to_be_enabled()
    await drawer.get_by_label('审批意见').fill('已核对制度和可见范围，同意在财务部使用。')
    await drawer.get_by_label('审批意见').blur()
    await page.mouse.move(0, 0)
    x, y, w, _ = await bounds(drawer)
    _, by, _, bh = await bounds(approve)
    await capture(page, 'agent-review', approve, step=7, crop=(x, y, w, by + bh - y + 36), pin='tr')
    await approve.click()
    await expect(page.get_by_role('button', name=re.compile(ASSISTANT + '.*已通过'))).to_be_visible()
    assert len(decisions) == 1 and decisions[0]['approve'] and decisions[0]['department_id'] == DEPARTMENT['id']


async def check_member(member, application):
    page = member.page
    config = application['config']
    summary = {
        **{key: config[key] for key in ('name', 'description', 'welcome_message')},
        'id': application['agent_id'],
    }
    assert application['status'] == 'approved' and summary['name'] == ASSISTANT
    assert config['department_id'] == DEPARTMENT['id']
    await page.route(
        '**/api/auth/me',
        lambda route: route.fulfill(
            json={
                'id': 'member-1',
                'username': '许晴',
                'is_admin': False,
                'department_id': DEPARTMENT['id'],
                'permissions': granted_permissions('platform:agents:use'),
            }
        ),
    )
    await page.route('**/api/agents/plaza?*', lambda route: route.fulfill(json={'items': [summary], 'total': 1}))
    await page.route('**/api/agents/plaza/agent-1', lambda route: route.fulfill(json=summary))
    await page.route('**/api/agents/agent-1/conversations?plaza=true', lambda route: route.fulfill(json=[]))
    await page.goto(member.origin + '/agents')
    await expect(page.get_by_role('button', name='上架审批')).to_have_count(0)
    await expect(page.get_by_role('button', name='上架申请')).to_have_count(0)
    await page.get_by_role('button', name='使用' + ASSISTANT, exact=True).click()
    await expect(page.get_by_role('textbox', name='发送给助手的消息')).to_be_enabled()
    await expect(page.locator('.assistant-chat__welcome')).to_contain_text(WELCOME)
    assert urlparse(page.url).path == '/agents/plaza/agent-1/chat'


async def run():
    demo = ReleaseDemo()
    await demo.asyncSetUp()
    try:
        await debug_and_enable(demo)
        application = await apply(demo)
        for step in (review, check_member):
            actor = DeveloperBoundary()
            await actor.asyncSetUp()
            try:
                await step(actor, application)
            finally:
                await actor.asyncTearDown()
        # The owner sees a separate update application after publication.
        version = demo.agent['version'] + 1
        demo.agent.update(
            version=version,
            plaza_version=version,
            plaza_department_id=application['config']['department_id'],
            plaza_allow_source_display=application['config']['allow_source_display'],
        )
        await demo.open_agents()
        await demo.choose_agent_action('申请更新')
        dialog = demo.page.get_by_role('dialog', name='申请更新')
        await expect(dialog).to_contain_text(LIBRARY)
        await expect(dialog.locator('.ant-select-selection-item')).to_have_text(DEPARTMENT['name'])
        await expect(dialog.get_by_role('button', name='申请更新')).to_be_disabled()
    finally:
        await demo.asyncTearDown()


if __name__ == '__main__':
    asyncio.run(run())
