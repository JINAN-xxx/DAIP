"""Capture a complete agent creation flow using the built frontend and local HTTP fixtures."""

import asyncio

from agent_knowledge_policy_regressions import AgentKnowledgePolicyRegressions
from guide_capture import bounds, capture
from knowledge import LIBRARY
from permission_fixture import granted_permissions
from playwright.async_api import expect
from tasks import ASSISTANT, WELCOME

DESCRIPTION = '核对差旅报销凭证，查询申请时限。'
MODEL_NAME = '日常助手'
LIBRARY_ID = 'kb-a'
PROMPT = (
    '你是差旅报销助手。只依据提供的制度资料回答。\n'
    '先给出结论，再列出需要的凭证和提交时限。\n'
    '资料没有说明的内容，请明确说「现有制度未说明」，建议向财务人员确认。不要编造金额、日期或条款。'
)


class EditorDemo(AgentKnowledgePolicyRegressions):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.config.update(
            name=ASSISTANT,
            description=DESCRIPTION,
            welcome_message=WELCOME,
            system_prompt=PROMPT,
            model_id='model-1',
            knowledge_base_ids=[LIBRARY_ID],
            knowledge_top_k=8,
            skill_slugs=[],
            max_tokens=2048,
            temperature=0.7,
            application_id=None,
        )
        self.agent.update(self.config)
        self.base.update(name=LIBRARY, id=LIBRARY_ID)
        user = {
            'id': 'user-1',
            'username': '林晓',
            'is_admin': False,
            'permissions': granted_permissions(
                'platform:overview:read',
                'platform:agents:use',
                'platform:agents:create',
                'platform:agents:update',
                'platform:agents:debug',
                'platform:agents:publish',
                'platform:agents:plaza_publish',
                'platform:models:read',
                'platform:knowledge:query',
                'platform:skills:use',
                'platform:developer:create',
            ),
        }
        await self.page.route('**/api/auth/me', lambda route: route.fulfill(json=user))
        await self.page.route(
            '**/api/runs/unread',
            lambda route: route.fulfill(json={'chat': [], 'work': []}),
        )
        await self.page.route(
            '**/api/agents/plaza*',
            lambda route: route.fulfill(json={'items': [], 'total': 0}),
        )

    async def knowledge_available(self, route):
        await route.fulfill(json=[self.base])

    async def models(self, route):
        common = {
            'connection_id': 'connection-1',
            'max_output_tokens': 4096,
            'enabled': True,
        }
        await route.fulfill(
            json=[
                {
                    **common,
                    'id': 'model-1',
                    'name': MODEL_NAME,
                    'upstream_model': 'team-chat',
                    'model_type': 'chat',
                    'capabilities': ['chat', 'stream'],
                },
                {
                    **common,
                    'id': 'rank-1',
                    'name': '统一重排模型',
                    'upstream_model': 'rank',
                    'model_type': 'rerank',
                    'capabilities': ['rerank'],
                },
            ]
        )

    async def policy(self, route):
        self.policy_calls.append(route.request.post_data_json)
        await route.fulfill(json={'model_id': 'rank-1', 'source': 'platform_default'})


async def section_step(page, name, section, field, step):
    await field.blur()
    await section.evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})")
    await page.mouse.move(0, 0)
    x, y, width, height = await bounds(section)
    if step == 2:
        _, top, _, _ = await bounds(page.locator('.editor-section-nav'))
        height += y - top
        y = top
    await capture(
        page,
        name,
        field,
        step=step,
        crop=(x - 12, y - 9, width + 24, height + 18),
        pin='tr',
    )


async def select_option(page, section, name, value):
    field = section.get_by_role('combobox', name=name)
    await field.click()
    await page.locator('.ant-select-dropdown:visible').get_by_text(value, exact=True).click()
    await expect(field).to_have_attribute('aria-expanded', 'false')
    await field.blur()
    selected = section.locator('.ant-select-selector').filter(has_text=value)
    await expect(selected).to_contain_text(value)
    return selected


async def run():
    demo = EditorDemo()
    await demo.asyncSetUp()
    try:
        demo.agents = []
        page = demo.page
        await page.set_viewport_size({'width': 1080, 'height': 800})
        await page.goto(demo.origin + '/agents')
        mine = page.get_by_role('tab', name='我的助手', exact=True)
        await mine.click()
        await expect(mine).to_have_attribute('aria-selected', 'true')
        create = page.get_by_role('button', name='新建智能助手', exact=True)
        await expect(create).to_be_enabled()
        await page.mouse.move(0, 0)
        x, y, width, _ = await bounds(page.locator('.agent-management-page'))
        _, controls_y, _, controls_height = await bounds(page.locator('.agent-controls'))
        await capture(
            page,
            'agent-new',
            create,
            step=1,
            crop=(x, y, width, controls_y + controls_height + 12 - y),
        )
        await create.click()

        await page.set_viewport_size({'width': 1392, 'height': 960})
        editor = page.locator('.agent-editor--page')
        basic = editor.locator('#agent-config-basic')
        title = basic.get_by_label('智能助手名称', exact=True)
        await title.fill(ASSISTANT)
        await basic.get_by_label('描述', exact=True).fill(DESCRIPTION)
        welcome = basic.get_by_label('欢迎语', exact=True)
        await welcome.fill(WELCOME)
        await welcome.blur()
        await section_step(page, 'agent-basic', basic, title, 2)

        instructions = editor.locator('#agent-config-prompt')
        prompt = instructions.get_by_label('系统提示词', exact=True)
        await prompt.fill(PROMPT)
        await section_step(page, 'agent-prompt', instructions, prompt, 3)

        resources = editor.locator('#agent-config-resources')
        knowledge = await select_option(page, resources, '知识库', LIBRARY)
        await expect(resources.locator('.knowledge-policy')).to_contain_text('使用平台默认重排模型')
        await expect(resources.get_by_role('spinbutton')).to_have_value('8')
        await section_step(page, 'agent-knowledge', resources, knowledge, 4)

        runtime = editor.locator('#agent-config-runtime')
        model = await select_option(page, runtime, '模型', MODEL_NAME)
        await expect(runtime.get_by_label('最大输出 Token', exact=True)).to_have_value('2048')
        await section_step(page, 'agent-model', runtime, model, 5)
        await editor.get_by_role('button', name='保存', exact=True).click()
        await expect(editor.get_by_text('所有更改已保存', exact=True)).to_be_visible()
        assert len(demo.posts) == 1
        for key, expected in demo.config.items():
            assert demo.posts[0][key] == expected, key
        assert demo.agent['status'] == 'disabled'
    finally:
        await demo.asyncTearDown()


if __name__ == '__main__':
    asyncio.run(run())
