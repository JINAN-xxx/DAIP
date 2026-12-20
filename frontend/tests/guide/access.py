"""Capture model onboarding and developer access with local demo data only."""

import asyncio
import re
import sys
from pathlib import Path
from uuid import UUID

from guide_capture import bounds, capture
from model_management_regressions import ModelManagementRegressions
from playwright.async_api import expect


def demo_scopes() -> dict:
    # The backend's public scope names are pure data. Never use a live account here.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'backend' / 'src'))
    try:
        from daip.modules.developer.scopes import scope_catalog
        from daip.shared.principal import Principal

        return scope_catalog(Principal(id=UUID(int=1), username='林晓', is_admin=True))
    finally:
        sys.path.pop(0)


async def model_steps(fixture: ModelManagementRegressions) -> None:
    page = fixture.page
    await page.goto(fixture.origin + '/credentials')
    await page.get_by_role('button', name='新增凭据', exact=True).click()
    drawer = page.locator('.ant-drawer-open .ant-drawer-content')
    await drawer.get_by_placeholder('例如：团队模型服务').fill('团队服务')
    await drawer.get_by_placeholder('https://api.example.com/v1').fill('https://models.example/v1')
    key = drawer.get_by_placeholder('密钥仅用于本次提交，保存后不会回显')
    await expect(key).to_be_empty()
    await drawer.get_by_text('新建服务商凭据', exact=True).click()
    await capture(
        page, 'model-credentials', drawer.locator('.ant-input-password'), step=1, crop=(660, 0, 620, 350), pin='tr'
    )

    await page.goto(fixture.origin + '/models')
    await page.get_by_role('button', name='接入模型', exact=True).click()
    await drawer.get_by_placeholder('例如：日常助手').fill('日常助手')
    upstream = drawer.get_by_placeholder('填写服务商提供的模型 ID')
    await upstream.fill('team-chat')
    await drawer.locator('.ant-form-item').filter(has_text='最大输出 tokens').get_by_role('spinbutton').fill('4096')
    await drawer.get_by_role('heading', name='模型信息').click()
    await expect(drawer).to_contain_text('团队服务')
    await capture(page, 'model-register', upstream, step=2, crop=(440, 0, 840, 620), pin='tr')

    # Test the example response without contacting a provider or changing the model catalog.
    await page.route(
        '**/api/models/model-1/trial',
        lambda route: route.fulfill(
            status=202,
            json={
                'id': 'trial-1',
                'resource_type': 'connection_test',
                'resource_id': 'model-1',
                'status': 'completed',
                'attempt_id': 'attempt-1',
                'attempt_no': 1,
                'revision': 2,
                'projection_seq': 1,
                'text': '你好，我是日常助手。',
                'error': None,
                'created_at': '2026-10-23T00:00:00Z',
                'usage': {'input_tokens': 16, 'output_tokens': 8, 'status': 'known'},
            },
        ),
    )
    await page.goto(fixture.origin + '/models')
    detail = await fixture.open_model_details()
    await detail.get_by_role('button', name='测试模型', exact=True).click()
    trial = page.locator('.model-trial-modal[role="dialog"]')
    await trial.get_by_label('测试内容').fill('请用一句话介绍自己。')
    await trial.get_by_role('button', name='提交测试', exact=True).click()
    await expect(trial).to_contain_text('测试完成')
    await trial.locator('.ant-modal-title').hover(trial=True)
    await page.mouse.move(0, 0)
    await capture(
        page,
        'model-trial',
        trial.locator('.trial-result'),
        step=3,
        crop=await bounds(trial.locator('.ant-modal-content')),
        pin='bl',
    )


async def developer_steps(fixture: ModelManagementRegressions) -> None:
    page = fixture.page
    catalog = demo_scopes()
    await page.route('**/api/developer/applications/scope-catalog*', lambda route: route.fulfill(json=catalog))
    await page.goto(fixture.origin + '/developer')
    await page.get_by_role('button', name='新建应用', exact=True).click()
    dialog = page.get_by_role('dialog', name='新建应用', exact=True)
    app_name = '差旅问答服务'
    await dialog.get_by_placeholder('例如内部智能工具').fill(app_name)
    save = dialog.get_by_role('button', name=re.compile(r'^保\s*存$'))
    await dialog.locator('.ant-modal-title').click()
    await capture(page, 'dev-create', save, step=1, crop=await bounds(dialog.locator('.ant-modal-content')))
    await save.click()
    await expect(dialog).to_be_hidden()

    await page.goto(fixture.origin + '/developer?applicationId=app-1&tab=overview')
    await expect(page.get_by_role('heading', name=app_name, exact=True)).to_be_visible()
    await page.get_by_role('tab', name='访问密钥', exact=True).click()
    await expect(page.get_by_text('暂无访问密钥', exact=True)).to_be_visible()
    create = page.get_by_role('button', name='创建密钥', exact=True)
    await capture(page, 'dev-keys', create, step=2, crop=(229, 59, 1034, 206))

    # Only show the capability form. Never submit an issuance request.
    await create.click()
    dialog = page.get_by_role('dialog', name='创建访问密钥', exact=True)
    await dialog.get_by_label('密钥名称', exact=True).fill('差旅服务后端')
    option = dialog.get_by_role('checkbox', name=re.compile('模型调用'))
    await option.check()
    await expect(dialog.get_by_text('调用允许列表中的模型', exact=True)).to_be_visible()
    await page.mouse.move(0, 0)
    target = dialog.locator('.ant-checkbox-wrapper').filter(has_text='模型调用')
    await capture(page, 'dev-grants', target, step=3, crop=(340, 16, 600, 268), pin='tr')


async def run() -> None:
    fixture = ModelManagementRegressions()
    await fixture.asyncSetUp()
    try:
        page = fixture.page
        await page.set_viewport_size({'width': 1280, 'height': 800})
        await page.route(
            '**/api/auth/me',
            lambda route: route.fulfill(
                json={
                    'id': 'user-1',
                    'username': '林晓',
                    'is_admin': True,
                }
            ),
        )
        await page.route('**/api/runs/unread', lambda route: route.fulfill(json={'chat': [], 'work': []}))
        await model_steps(fixture)
        await developer_steps(fixture)
    finally:
        await fixture.asyncTearDown()


if __name__ == '__main__':
    asyncio.run(run())
