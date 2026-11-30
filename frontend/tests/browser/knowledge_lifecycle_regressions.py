"""Preparation observation, cancellation acknowledgement and lazy permission UI regressions."""

import asyncio
import contextlib
import copy
import json
import re
import unittest
from urllib.parse import urlparse
from playwright.async_api import expect
from knowledge_regressions import KnowledgeUIRegressions
from work_regressions import WorkUIRegressions
from knowledge_preparation_regressions import (
    AgentKnowledgePreparation,
)


class Evidence:
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.traffic = []
        self.responses = []
        self.observations = {}
        self.bad_network = []
        self.page.on(
            "request",
            lambda r: (
                self.traffic.append(
                    {"method": r.method, "url": r.url, "body": r.post_data}
                )
                if "/api/" in r.url
                else None
            ),
        )

        async def response(received):
            if "/api/" not in received.url:
                return
            record = {
                "url": received.url,
                "status": received.status,
                "method": received.request.method,
            }
            try:
                record["json"] = await received.json()
            except Exception:
                pass
            self.responses.append(record)

        self.page.on("response", response)

        async def boundary(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc == urlparse(
                self.origin
            ).netloc and not parsed.path.startswith("/api/"):
                await route.continue_()
            else:
                self.bad_network.append(route.request.url)
                await route.abort()

        await self.context.route("**/*", boundary)

    async def asyncTearDown(self):
        self.assertEqual(self.bad_network, [])
        await super().asyncTearDown()


class KnowledgeQuality(Evidence, KnowledgeUIRegressions):
    async def test_unknown_metadata_create_does_not_offer_idempotent_resubmit(self):
        requests = []

        async def unavailable(route):
            if route.request.method == "POST":
                requests.append(route.request.post_data_json)
                await route.fulfill(
                    status=503,
                    json={"error": {"code": "unavailable", "message": "创建结果未知"}},
                )
            else:
                await route.fallback()

        await self.page.route(self.origin + "/api/knowledge/bases", unavailable)
        await self.page.goto(self.origin + "/knowledge")
        await self.page.get_by_role("button", name="新建知识库", exact=True).click()
        dialog = self.page.get_by_role("dialog")
        await dialog.get_by_label("知识库名称", exact=True).fill("待核对知识库")
        save = dialog.get_by_role("button", name=re.compile(r"^保\s*存$"))
        await save.click()
        await expect(dialog.get_by_text("创建结果未知", exact=True)).to_be_visible()
        await expect(save).to_be_disabled()
        await expect(dialog).not_to_contain_text("同一请求标识")
        await dialog.get_by_role("button", name="Close", exact=True).click()
        await expect(dialog).not_to_be_visible()
        self.assertEqual(len(requests), 1)

    async def test_sharing_dialog_stays_open_while_permissions_load(self):
        requested, release = asyncio.Event(), asyncio.Event()
        acl_reads, file_acl_reads = [], []
        async def delayed_acl(route):
            acl_reads.append(route.request.url)
            requested.set()
            await release.wait()
            with contextlib.suppress(Exception):
                await route.fulfill(json={'base': self.base, 'entries': [],
                    'builtin_permissions': [{'source': 'owner', 'enabled': True, 'deny_overridable': False}]})
        async def source_acl(route):
            file_acl_reads.append(route.request.url)
            await route.fulfill(status=403, json={'error': {'code': 'forbidden', 'message': '不允许更改原文权限'}})
        await self.page.route(self.origin + '/api/knowledge/bases/base-1/acl', delayed_acl)
        await self.page.route(self.origin + '/api/files/file-1/acl', source_acl)
        try:
            await self.page.goto(self.origin + '/knowledge/base-1/documents')
            await self.page.get_by_role('button', name='共享', exact=True).click()
            await asyncio.wait_for(requested.wait(), 4)
            modal = self.page.get_by_role('dialog', name='共享', exact=False)
            await expect(modal).to_be_visible()
            release.set()
            await expect(modal.get_by_role('button', name='生成一次性邀请链接', exact=True)).to_be_enabled()
            self.assertEqual(len(acl_reads), 1)
            self.assertEqual(file_acl_reads, [])
            await expect(self.page.get_by_role('dialog')).to_have_count(1)
        finally:
            release.set()

    async def test_query_cancellation_invalidates_a_delayed_old_get(self):
        self.preparation.update(status="waiting_models", phase="embedding", hits=[])
        stale = copy.deepcopy(self.preparation)
        started, release = asyncio.Event(), asyncio.Event()

        async def observe(route):
            started.set()
            await release.wait()
            with contextlib.suppress(Exception):
                await route.fulfill(json=stale)

        cancels = []

        async def cancel(route):
            cancels.append(route.request.url)
            self.preparation.update(status="cancelled", phase="cancelled")
            await route.fulfill(json=self.preparation)

        await self.page.route(self.origin + "/api/knowledge/preparations/prep-1", observe)
        await self.page.route(self.origin + "/api/knowledge/preparations/prep-1/cancel", cancel)
        try:
            await self.page.goto(self.origin + "/knowledge/base-1/query")
            await self.page.get_by_role("textbox", name="检索问题", exact=True).fill(
                "范围隔离问题"
            )
            await self.page.get_by_role("button", name="检索", exact=True).click()
            await asyncio.wait_for(started.wait(), 4)
            await self.page.get_by_role("button", name="取消检索", exact=True).click()
            await expect(
                self.page.get_by_text("检索已取消", exact=True)
            ).to_be_visible()
            release.set()
            await self.page.wait_for_timeout(700)
            await expect(
                self.page.get_by_role("button", name="检索", exact=True)
            ).to_be_enabled()
            self.observations.update(
                cancel_posts=len(cancels), paid_posts=len(self.queries)
            )
            self.assertEqual(len(cancels), 1)
            self.assertEqual(len(self.queries), 1)
        finally:
            release.set()

    async def test_unavailable_graph_stays_disabled_for_retained_graph_settings(self):
        self.base.update(enable_knowledge_graph=True, graph_status='pending', llm_model_id='graph-model')
        await self.page.goto(self.origin + '/knowledge/base-1/documents')
        graph = self.page.get_by_role('tab', name='知识图谱', exact=True)
        await expect(graph).to_be_disabled()
        self.assertTrue(self.page.url.endswith('/documents'))

    async def test_query_graph_choice_stays_disabled_when_capability_unavailable(self):
        self.base.update(
            enable_knowledge_graph=True,
            graph_status="pending",
            llm_model_id="graph-model",
        )
        await self.page.goto(self.origin + "/knowledge/base-1/query")
        await self.page.get_by_role("button", name="高级诊断", exact=True).click()
        await self.page.locator(".query-controls .ant-select").first.click()
        option = self.page.locator(".ant-select-item-option").filter(
            has_text="知识图谱"
        )
        self.observations["graph_option_class"] = await option.get_attribute("class")
        if (
            "ant-select-item-option-disabled"
            not in self.observations["graph_option_class"]
        ):
            await option.click()
            await self.page.get_by_role("textbox", name="检索问题", exact=True).fill(
                "图谱目标的问题"
            )
            await self.page.get_by_role("button", name="检索", exact=True).click()
            await expect(self.page.locator(".query-passage")).to_have_count(1)
            self.observations["query_bodies"] = self.queries
        self.assertIn(
            "ant-select-item-option-disabled", self.observations["graph_option_class"]
        )

    async def test_switching_base_aborts_old_preview_and_preserves_scope(self):
        start, release = asyncio.Event(), asyncio.Event()

        async def delayed(route):
            start.set()
            await release.wait()
            with contextlib.suppress(Exception):
                await route.fulfill(
                    json={
                        "document_id": "doc-1",
                        "file_id": "file-1",
                        "text": "旧库迟到预览",
                        "parser_version": "native-v1",
                        "chunk_count": 1,
                    }
                )

        await self.page.route(
            self.origin + "/api/knowledge/bases/base-1/documents/doc-1/preview", delayed
        )
        self.bases.append({**self.base, "id": "base-2", "name": "另一知识库"})
        await self.page.route(
            self.origin + "/api/knowledge/bases/base-2", lambda r: r.fulfill(json=self.bases[1])
        )
        for suffix, payload in [
            ("documents", {"items": [], "total": 0}),
            ("folders", []),
            ("jobs", []),
        ]:

            async def reply(route, request, payload=payload):
                await route.fulfill(json=payload)

            await self.page.route(lambda url, suffix=suffix: urlparse(url).path == "/api/knowledge/bases/base-2/" + suffix, reply)
        try:
            await self.page.goto(self.origin + "/knowledge/base-1/documents")
            await self.page.get_by_role(
                "button", name="业务说明.txt", exact=True
            ).click()
            await asyncio.wait_for(start.wait(), 4)
            await (
                self.page.get_by_role("dialog")
                .get_by_role("button", name="Close", exact=True)
                .click()
            )
            await self.page.get_by_role("button", name="返回知识库", exact=True).click()
            await (
                self.page.get_by_role("button", name="打开知识库：另一知识库", exact=True)
                .click()
            )
            release.set()
            await self.page.wait_for_timeout(180)
            await expect(
                self.page.get_by_role("heading", name="另一知识库", exact=True)
            ).to_be_visible()
            self.assertEqual(
                await self.page.get_by_text("旧库迟到预览", exact=True).count(), 0
            )
            self.assertEqual(await self.page.get_by_role("dialog").count(), 0)
        finally:
            release.set()


class WorkQuality(Evidence, WorkUIRegressions):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.task['current_run_id']='work-run'
        self.run.update(status='running',revision=1,projection_seq=1)
        self.cancels=0

    async def test_lost_cancel_response_can_be_confirmed_by_get(self):
        async def stop(route):
            self.cancels+=1
            self.run.update(status='cancelled',revision=3,projection_seq=3)
            self.task.update(current_run_id=None,execution_state='cancelled',version=2)
            await route.fulfill(status=503,json={'error':{'code':'unavailable','message':'停止响应丢失'}})
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs/work-run/cancel',stop)
        await self.open_task()
        await self.page.get_by_role('button',name='停止',exact=True).click()
        await expect(self.page.get_by_text('停止响应丢失',exact=True)).to_be_visible()
        await self.page.get_by_role('button',name='恢复查看',exact=True).click()
        await expect(self.page.get_by_role('textbox',name='工作消息',exact=True)).to_be_enabled()
        self.assertEqual(self.cancels,1)
        self.assertEqual(self.runs,[])

    async def test_cancel_requested_is_observed_without_reposting_stop(self):
        async def stop(route):
            self.cancels+=1
            self.run.update(status='cancel_requested',revision=3,projection_seq=3)
            await route.fulfill(json=self.run)
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs/work-run/cancel',stop)
        await self.open_task()
        button=self.page.get_by_role('button',name='停止',exact=True)
        await button.click()
        await expect(button).to_be_disabled()
        await self.page.wait_for_timeout(150)
        self.assertEqual(self.cancels,1)

    async def test_confirmed_cancel_replaces_old_observation_scope(self):
        started,release=asyncio.Event(),asyncio.Event()
        stale=copy.deepcopy(self.run)
        async def stream(route):
            started.set();await release.wait()
            with contextlib.suppress(Exception):
                await route.fulfill(content_type='text/event-stream',body='event: snapshot\ndata: '+json.dumps(stale)+'\n\n')
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs/work-run/events',stream)
        await self.open_task()
        try:
            await asyncio.wait_for(started.wait(),3)
            await self.page.get_by_role('button',name='停止',exact=True).click()
            await expect(self.page.get_by_role('textbox',name='工作消息',exact=True)).to_be_enabled()
        finally:release.set()
        await expect(self.page.get_by_role('button',name='停止',exact=True)).to_have_count(0)


class AgentQuality(Evidence, AgentKnowledgePreparation):
    async def test_cancel_requested_recovery_observes_without_reposting_cancel(self):
        reads = 0

        async def observe(route):
            nonlocal reads
            reads += 1
            await route.fulfill(
                status=503,
                json={"error": {"code": "unavailable", "message": "试聊观察失败"}},
            )

        async def cancel(route):
            self.preparation_cancels += 1
            self.preparation.update(status="cancel_requested", phase="cancel_requested")
            await route.fulfill(json=self.preparation)

        await self.page.route(self.origin + "/api/knowledge/preparations/prep-agent", observe)
        await self.page.route(self.origin + "/api/knowledge/preparations/prep-agent/cancel", cancel)
        await self.open_agents()
        await self.choose_agent_action('调试')
        drawer = self.page.locator(".ant-drawer-open .ant-drawer-content")
        await drawer.get_by_role("textbox", name="调试消息", exact=True).fill(
            "工作时间？"
        )
        await drawer.get_by_role("button", name="发送", exact=True).click()
        await expect(drawer.get_by_text("正在检索知识库", exact=True)).to_be_visible()
        await drawer.get_by_role("button", name="停止生成", exact=True).click()
        await expect(drawer.get_by_text("试聊观察失败", exact=True)).to_be_visible()
        await self.page.unroute(self.origin + "/api/knowledge/preparations/prep-agent", observe)
        await drawer.get_by_role("button", name="恢复查看", exact=True).click()
        await self.page.wait_for_timeout(180)
        self.observations.update(
            cancel_posts=self.preparation_cancels, reads_before_recovery=reads
        )
        self.assertEqual(
            self.preparation_cancels,
            1,
            "Recovery reposted cancellation although cancel_requested had already been acknowledged",
        )


class WorkMultiTurnQuality(Evidence, WorkUIRegressions):
    async def test_previous_terminal_run_does_not_shadow_new_run_ack(self):
        admissions=[]
        cancels=[]
        async def admit(route):
            admissions.append(route.request.post_data_json)
            if len(admissions)==2:self.run.update(id='next-run',status='running',revision=1,projection_seq=1)
            await self.respond(route)
        async def next_run(route):
            if route.request.url.endswith('/cancel'):
                cancels.append(route.request.url)
                self.run.update(status='cancel_requested',revision=3,projection_seq=3)
            if route.request.url.endswith('/events'):
                return await route.fulfill(content_type='text/event-stream',body='event: snapshot\ndata: '+json.dumps(self.run)+'\n\n')
            await route.fulfill(json=self.run)
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs',admit)
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs/next-run**',next_run)
        await self.open_task()
        text=self.page.get_by_role('textbox',name='工作消息',exact=True)
        await text.fill('先完成第一轮')
        await self.page.get_by_role('button',name='发送',exact=True).click()
        await expect(self.page.get_by_text('核实后的结论',exact=True)).to_be_visible()
        await expect(text).to_be_enabled()
        await text.fill('再生成一份报告')
        await self.page.get_by_role('button',name='发送',exact=True).click()
        stop=self.page.get_by_role('button',name='停止',exact=True)
        await stop.click()
        await expect(stop).to_be_disabled()
        self.assertEqual(len(cancels),1)
        self.assertEqual(len(admissions),2)


CASES = [
    (KnowledgeQuality, "test_sharing_dialog_stays_open_while_permissions_load"),
    (KnowledgeQuality, "test_query_cancellation_invalidates_a_delayed_old_get"),
    (WorkQuality, "test_cancel_requested_is_observed_without_reposting_stop"),
    (WorkQuality, "test_confirmed_cancel_replaces_old_observation_scope"),
    (
        KnowledgeQuality,
        "test_unavailable_graph_stays_disabled_for_retained_graph_settings",
    ),
    (
        KnowledgeQuality,
        "test_query_graph_choice_stays_disabled_when_capability_unavailable",
    ),
    (KnowledgeQuality, "test_switching_base_aborts_old_preview_and_preserves_scope"),
    (AgentQuality, "test_cancel_requested_recovery_observes_without_reposting_cancel"),
]


def load_tests(loader, tests, pattern):
    # Inherited fixture classes are setup helpers; their suites run separately.
    return unittest.TestSuite(
        [
            *(cls(name) for cls, name in CASES),
            WorkMultiTurnQuality(
                "test_previous_terminal_run_does_not_shadow_new_run_ack"
            ),
            KnowledgeQuality(
                "test_unknown_metadata_create_does_not_offer_idempotent_resubmit"
            ),
            WorkQuality("test_lost_cancel_response_can_be_confirmed_by_get"),
        ]
    )


if __name__ == "__main__":
    unittest.main(verbosity=2)
