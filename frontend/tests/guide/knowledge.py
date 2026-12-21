"""Capture the knowledge tutorial with an isolated library and downloadable example PDF."""

import asyncio
import re

from guide_capture import OUTPUT, bounds, capture
from knowledge_upload_regressions import KnowledgeUploadLifecycle
from permission_fixture import granted_permissions
from playwright.async_api import expect

LIBRARY = '团队差旅报销制度'
FILENAME = '差旅报销制度.pdf'
QUESTION = '出差结束后，多久内需要提交报销申请？'
PASSAGE = '出差人员应在出差结束后 10 个工作日内提交报销申请，并附差旅审批单、交通票据和住宿发票。'


async def sample_pdf(page):
    """The uploaded file and the download link use exactly the same sample."""
    deadline, documents = PASSAGE.split('，并附')
    await page.set_content(f"""
        <!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>差旅报销制度（示例）</title>
        <style>
            @page {{ size: A5; margin: 17mm 16mm; }}
            body {{ margin: 0; color: #262b39; font: 11pt/1.8 "WenQuanYi Zen Hei", sans-serif; }}
            header {{ border-bottom: 1px solid #d8dbe7; }}
            small {{ font-size: 10pt; color: #5841bd; }}
            h1 {{ font-size: 23pt; margin: 7px 0 16px; }}
            h2 {{ font-size: 13pt; margin: 22px 0 5px; }}
            p {{ margin: 0; }}
            footer {{ border-top: 1px solid #d8dbe7; margin-top: 28px; padding: 13px 0;
                       font-size: 9pt; color: #555b6c; }}
        </style>
        <header><small>知识库示例 · 演示数据</small><h1>差旅报销制度</h1></header>
        <h2>一、申请时限</h2><p>{deadline}，<br>并附{documents}</p>
        <h2>二、票据要求</h2>
        <p>交通票据上的日期、出发地和目的地应与审批单一致。<br>提交住宿发票时，请一并提供注明入住人、住宿日期及金额的住宿明细。</p>
        <h2>三、审批流程</h2>
        <p>直属负责人确认出差事由后，财务人员核对费用和票据。如需补充材料，申请人可在原申请中补齐后重新提交。</p>
        <footer>本示例仅供教程练习。实际报销请以所在单位的制度为准。</footer>
        </html>
    """)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    return await page.pdf(path=OUTPUT / FILENAME, prefer_css_page_size=True)


async def capture_dialog(page, name, dialog, action, step):
    await expect(action).to_be_enabled()
    panel = dialog.locator('.ant-modal-content')
    # Wait for the modal zoom to settle before measuring its edges.
    await panel.hover(trial=True)
    await capture(page, name, action, step=step, crop=await bounds(panel), pin='tr')


class TravelLibrary(KnowledgeUploadLifecycle):
    def source(self):
        return {
            **super().source(),
            'original_filename': FILENAME,
            'display_name': FILENAME,
            'mime': 'application/pdf',
            'size': len(self.pdf),
        }

    async def prepare(self):
        await self.page.set_viewport_size({'width': 1280, 'height': 800})
        self.confirm_import = True
        self.bases = []
        self.base.update(document_count=0, owner_name='我')
        self.document = self.documents.pop()
        self.preparation['hits'][0].update(title=FILENAME, content=PASSAGE, file_id='staged-file')
        self.pdf = await sample_pdf(self.page)
        self.document.update(file_id='staged-file', file_name=FILENAME, mime='application/pdf', file_size=len(self.pdf))
        await self.page.route(
            '**/api/auth/me',
            lambda route: route.fulfill(
                json={
                    'id': 'user-1',
                    'username': 'demo',
                    'display_name': '林晓',
                    'is_admin': False,
                    'permissions': granted_permissions(
                        'platform:knowledge:create',
                        'platform:knowledge:import',
                        'platform:knowledge:query',
                        'platform:knowledge:share',
                    ),
                }
            ),
        )
        await self.page.route(
            '**/api/knowledge/bases/base-1/documents/doc-1/preview',
            lambda route: route.fulfill(
                json={
                    'document_id': 'doc-1',
                    'file_id': 'staged-file',
                    'text': PASSAGE,
                    'parser_version': 'native-v1',
                    'chunk_count': 1,
                }
            ),
        )


async def run():
    demo = TravelLibrary()
    await demo.asyncSetUp()
    try:
        await demo.prepare()
        page = demo.page
        await page.goto(demo.origin + '/knowledge')
        await page.get_by_role('button', name='新建知识库', exact=True).click()
        create = page.get_by_role('dialog', name='创建知识库', exact=True)
        await create.get_by_label('知识库名称', exact=True).fill(LIBRARY)
        await create.get_by_label('知识库描述', exact=True).fill('供差旅报销助手查询报销时限、票据要求和审批流程。')
        await create.get_by_label('知识库描述', exact=True).blur()
        save = create.get_by_role('button', name=re.compile(r'^保\s*存$'))
        await capture_dialog(page, 'kb-create', create, save, 1)
        await save.click()
        await page.get_by_role('button', name=f'打开知识库：{LIBRARY}', exact=True).click()

        await page.get_by_role('button', name='添加资料', exact=True).click()
        upload = page.get_by_role('dialog', name='添加资料', exact=True)
        await upload.locator('input[type=file]').set_input_files(
            {'name': FILENAME, 'mimeType': 'application/pdf', 'buffer': demo.pdf}
        )
        await expect(upload.locator('.upload-name')).to_have_text(FILENAME)
        process = upload.get_by_role('button', name='添加并自动处理', exact=True)
        await capture_dialog(page, 'kb-upload', upload, process, 2)
        demo.documents.append(demo.document)
        demo.base.update(document_count=1)
        await process.click()
        await expect(upload).to_be_hidden()
        await expect(page.get_by_role('button', name=FILENAME, exact=True)).to_be_visible()
        await expect(page.locator('.ant-message-success')).to_have_count(0)

        await page.set_viewport_size({'width': 1136, 'height': 800})
        await page.get_by_role('tab', name='检索测试', exact=True).click()
        await page.get_by_role('textbox', name='检索问题', exact=True).fill(QUESTION)
        await page.get_by_role('button', name='检索', exact=True).click()
        passage = page.locator('.query-passage')
        await expect(passage).to_contain_text(PASSAGE)
        source = page.get_by_role('button', name=f'查看来源：{FILENAME}', exact=True)
        x, top, width, _ = await bounds(page.locator('.knowledge-detail'))
        _, y, _, height = await bounds(passage)
        await capture(page, 'kb-query', source, step=3, crop=(x, top, width, y + height + 20 - top), pin='tr')
        await source.click()
        preview = page.get_by_role('dialog', name=FILENAME, exact=True)
        await expect(preview).to_contain_text(PASSAGE)
        await preview.get_by_role('button', name='Close', exact=True).click()
        await expect(preview).to_be_hidden()

        await page.get_by_role('button', name='共享', exact=True).click()
        share = page.get_by_role('dialog', name=f'共享 · {LIBRARY}', exact=True)
        invite = share.get_by_role('button', name='生成一次性邀请链接', exact=True)
        await capture_dialog(page, 'kb-share', share, invite, 4)
    finally:
        await demo.asyncTearDown()


if __name__ == '__main__':
    asyncio.run(run())
