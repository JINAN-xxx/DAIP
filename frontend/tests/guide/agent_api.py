"""Capture the agent-only API key form without requesting or displaying a key."""

import asyncio

from agent_editor import LIBRARY_ID, MODEL_NAME, EditorDemo, section_step
from guide_capture import bounds, capture
from knowledge import LIBRARY
from permission_fixture import granted_permissions
from playwright.async_api import expect
from tasks import ASSISTANT

APPLICATION = '差旅问答服务'


async def run() -> None:
    demo = EditorDemo()
    await demo.asyncSetUp()
    try:
        page = demo.page
        await page.set_viewport_size({'width': 1392, 'height': 960})
        demo.app.update(name=APPLICATION)
        demo.agent.update(status='enabled')
        user = {
            'id': demo.agent['owner_id'],
            'username': '林晓',
            'is_admin': False,
            'permissions': granted_permissions(
                'platform:agents:use',
                'platform:agents:update',
                'platform:agents:publish',
                'platform:models:read',
                'platform:knowledge:query',
                'platform:developer:create',
                'platform:developer:invoke',
                'platform:developer:key_create',
            ),
        }
        await page.route('**/api/auth/me', lambda route: route.fulfill(json=user))
        await page.goto(demo.origin + '/agents/agent-1')
        editor = page.locator('.agent-editor--page')
        await expect(editor.get_by_role('heading', name=ASSISTANT, exact=True)).to_be_visible()
        await expect(editor.locator('#agent-config-resources')).to_contain_text(LIBRARY)
        await expect(editor.locator('.knowledge-policy')).to_contain_text('统一重排模型')
        runtime = editor.locator('#agent-config-runtime')
        await expect(runtime).to_contain_text(MODEL_NAME)
        application = runtime.locator('.application-field .ant-select-selector')
        await application.click()
        await page.locator('.ant-select-dropdown:visible').get_by_text(APPLICATION, exact=True).click()
        await expect(application).to_contain_text(APPLICATION)
        await editor.get_by_role('button', name='保存', exact=True).click()
        await expect(editor.get_by_text('所有更改已保存', exact=True)).to_be_visible()
        assert demo.posts[-1]['application_id'] == demo.app['id']
        assert demo.posts[-1]['knowledge_base_ids'] == [LIBRARY_ID]
        await section_step(page, 'agent-bind', runtime, application, 8)

        await editor.get_by_role('button', name='API 说明', exact=True).click()
        drawer = page.locator('.ant-drawer-open .ant-drawer-content')
        await expect(drawer.locator('.api-published')).to_contain_text(APPLICATION)
        await expect(drawer.locator('.api-endpoint')).to_contain_text('/v1/agents/agent-1/chat/completions')
        await expect(drawer).to_contain_text('知识检索计入此密钥的配额与用量')
        await expect(drawer).to_contain_text('快捷签发仅授权「' + ASSISTANT + '」')
        await expect(drawer.get_by_text('暂无访问密钥', exact=True)).to_be_visible()
        form = drawer.locator('.api-key-form')
        await expect(form.get_by_label('密钥名称', exact=True)).to_have_value(ASSISTANT + ' API')
        create = form.get_by_role('button', name='创建密钥', exact=True)
        await expect(create).to_be_enabled()
        await form.evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})")
        await form.hover(trial=True)
        await page.mouse.move(0, 0)
        # Include only the signing controls. The local preview URL is above the crop.
        section = drawer.locator('.api-section').filter(has=page.locator('.api-key-form'))
        x, y, width, _ = await bounds(section)
        _, top, _, height = await bounds(form)
        await capture(page, 'agent-api', create, step=8, crop=(x - 12, y + 2, width + 24, top + height - y), pin='tr')
        assert not demo.keys
    finally:
        await demo.asyncTearDown()


if __name__ == '__main__':
    asyncio.run(run())
