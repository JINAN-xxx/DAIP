"""Goal-driven workspace UI at isolated HTTP/SSE boundaries; no live model calls."""
import asyncio
import copy
import hashlib
import json
import re
import unittest
from urllib.parse import parse_qs, urlparse

from playwright.async_api import expect
from developer_regressions import DeveloperBoundary
from permission_fixture import granted_permissions
from attachment_events import transfer

STAMP = '2026-11-17T12:00:00Z'


class WorkUIRegressions(DeveloperBoundary):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.options = {
            'models': [{'id': 'model-1', 'name': '办公工作模型', 'max_output_tokens': 8192}],
            'skills': [{'slug': 'documents', 'name': '文档制作', 'description': '整理和制作文档', 'version': 1}],
            'can_execute_code': True, 'sandbox_available': True,
        }
        self.available_skills = [
            {'id': f'skill-{index}', 'slug': slug, 'name': name, 'description': f'{name}的处理方法',
             'package_version': '1.0.0', 'version': 1, 'status': 'enabled',
             'source': 'upload', 'revision_id': f'revision-{index}',
             'content_hash': f'hash-{index}', 'file_count': 1, 'total_bytes': 123}
            for index, (slug, name) in enumerate([
                ('documents', '文档制作'), ('sheets', '表格分析'), ('charts', '图表制作'),
                ('minutes', '会议纪要'), ('data', '数据核对'), ('report-check', '报告检查'),
                ('custom-review', '内部审阅')])
        ]
        self.options['skills'] = [{key: skill[key] for key in ('slug', 'name', 'description', 'version')}
                                  for skill in self.available_skills]
        self.task = self.make_task()
        self.tasks, self.runs, self.uploads, self.chat_requests, self.detaches = [], [], [], [], []
        self.run = {'id': 'work-run', 'resource_type': 'work_agent', 'resource_id': 'task-1',
                    'status': 'completed', 'attempt_id': 'attempt-1', 'attempt_no': 1,
                    'revision': 3, 'projection_seq': 2, 'text': '核实后的结论', 'reasoning': '',
                    'error': None, 'created_at': STAMP,
                    'usage': {'input_tokens': 20, 'output_tokens': 10, 'status': 'known'}}

    def make_task(self, identifier='task-1'):
        return {'id': identifier, 'owner_id': 'user-1', 'title': '研究目标', 'goal': '研究目标',
                'status': 'active', 'mode': 'agent', 'model_id': 'model-1', 'execution_state': 'idle',
                'version': 1, 'current_run_id': None, 'active_agent_id': None, 'preparation_id': None,
                'create_client_request_id': 'create-intent', 'created_at': STAMP, 'updated_at': STAMP,
                'configuration': {'model_id': 'model-1', 'skill_slugs': []},
                'members': [], 'messages': [], 'inputs': [], 'steps': [], 'artifacts': [], 'plan': []}

    async def test_history_shows_selected_skills_and_opens_web_sources(self):
        user = self.message('user', {'client_request_id': 'history', 'message': '查询今日政策'}, self.run)
        user['skill_snapshots'] = [
            {'slug': 'documents', 'name': '文档制作', 'loaded': True},
            {'slug': 'minutes', 'name': '会议纪要', 'loaded': False},
        ]
        self.task['messages'].append(user)
        reply = self.message('assistant', {'client_request_id': 'history'}, self.run)
        reply['web_sources'] = [
            {'title': '官方政策页面', 'url': 'https://example.org/policy', 'site_name': '政策网站'},
            {'title': '部署指南' * 35, 'url': 'https://docs.example.org/deploy', 'site_name': ''},
            {'title': '常见问题', 'url': 'https://example.org/faq', 'site_name': '政策网站'},
            {'title': '政策解读', 'url': 'https://example.org/guide', 'site_name': '政策网站'},
            {'title': '不可用的来源', 'url': 'javascript:void(0)', 'site_name': ''},
        ]
        self.task['messages'].append(reply)
        await self.open_task()
        skills = self.page.get_by_label('本轮技能', exact=True)
        await expect(skills.locator('.work-message__skill').filter(has_text='文档制作').get_by_text('已加载', exact=True)).to_be_visible()
        await expect(skills.locator('.work-message__skill').filter(has_text='会议纪要').get_by_text('已选择', exact=True)).to_be_visible()
        await expect(self.page.get_by_text('不可用的来源', exact=True)).to_have_count(0)
        link = self.page.get_by_role('link', name='官方政策页面')
        await expect(link).to_have_attribute('href', 'https://example.org/policy')
        await self.page.context.route('https://example.org/policy', lambda route: route.fulfill(
            body='政策原文', content_type='text/html; charset=utf-8'))
        async with self.page.expect_popup() as popup_info:
            await link.click()
        popup = await popup_info.value
        await expect(popup.get_by_text('政策原文')).to_be_visible()
        await popup.close()
        sources = self.page.get_by_role('region', name='网页来源', exact=True)
        await expect(sources.get_by_role('link')).to_have_count(3)
        await expect(sources.get_by_text('docs.example.org', exact=True)).to_be_visible()
        await sources.get_by_role('button', name='查看其余 1 条').click()
        await expect(sources.get_by_role('link', name='政策解读')).to_be_visible()
        await sources.get_by_role('button', name='收起来源').click()
        await expect(sources.get_by_role('link')).to_have_count(3)
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        bounds = await sources.bounding_box()
        self.assertIsNotNone(bounds)
        self.assertGreaterEqual(bounds['x'], 0)
        self.assertLessEqual(bounds['x'] + bounds['width'], 390)
        await self.page.reload()
        await expect(self.page.get_by_label('本轮技能', exact=True)).to_be_visible()
        await expect(self.page.get_by_role('link', name='官方政策页面')).to_be_visible()

    def message(self, role, body, run=None):
        return {'id': f'msg-{len(self.task["messages"])+1}', 'client_request_id': body['client_request_id'],
                'role': role, 'content': body.get('message', '') if role == 'user' else (run or self.run)['text'],
                'reasoning': '' if role == 'user' else (run or self.run).get('reasoning', ''),
                'run_id': None if run is None else run['id'],
                'status': 'completed' if run is None else run['status'],
                'usage': None if run is None else run['usage'], 'error': None if run is None else run['error'],
                'agent_id': None, 'agent_name_snapshot': None, 'agent_revision': None,
                'sequence': len(self.task['messages'])+1, 'created_at': STAMP}

    async def respond(self, route):
        parsed, method = urlparse(route.request.url), route.request.method
        path = parsed.path
        if path.startswith('/api/chat/'):
            self.chat_requests.append((method, path))
        if path == '/api/work/options':
            return await route.fulfill(json=self.options)
        if path == '/api/skills/available':
            return await route.fulfill(json=self.available_skills)
        if path == '/api/work/tasks':
            if method == 'POST':
                body = route.request.post_data_json
                self.posts.append(copy.deepcopy(body))
                self.task = self.make_task()
                self.task.update(goal=body['goal'], title=body['goal'][:40] or '新任务',
                                 model_id=body['model_id'], create_client_request_id=body['client_request_id'],
                                 configuration={key: body[key] for key in ('model_id', 'skill_slugs')})
                if body['goal']:
                    self.task['messages'].append(self.message('user', {'client_request_id': body['client_request_id'], 'message': body['goal']}))
                self.tasks = [self.task]
                return await route.fulfill(status=201, json=self.task)
            params = parse_qs(parsed.query)
            status = params.get('status', [None])[0]
            items = self.tasks
            if status:
                items = [item for item in items if item['status'] == status]
            elif params.get('include_archived') == ['false']:
                items = [item for item in items if item['status'] != 'archived']
            return await route.fulfill(json={'items': items, 'total': len(items), 'page': 1, 'page_size': 20})
        match = re.fullmatch(r'/api/work/tasks/([^/]+)(.*)', path)
        if match:
            task_id, suffix = match.groups()
            selected = next((item for item in self.tasks if item['id'] == task_id), self.task if self.task['id'] == task_id else None)
            if selected is None:
                return await route.fulfill(status=404, json={'error': {'code': 'task_not_found', 'message': '任务不存在'}})
            if suffix == '':
                if method == 'PATCH':
                    body = route.request.post_data_json
                    self.posts.append(body)
                    selected.update({key: value for key, value in body.items() if key != 'expected_version'})
                    if selected['configuration'] is not None:
                        selected['configuration'].update({key: body[key] for key in ('model_id', 'skill_slugs') if key in body})
                    selected['version'] += 1
                if method == 'DELETE':
                    self.tasks = [item for item in self.tasks if item['id'] != task_id]
                    return await route.fulfill(status=204)
                return await route.fulfill(json=selected)
            if suffix == '/files' and method == 'POST':
                name = parse_qs(parsed.query)['filename'][0]
                content = route.request.post_data_buffer or b''
                self.uploads.append((name, content))
                version = max((item['version'] for item in selected['inputs'] if item['name'] == name), default=0)+1
                selected['inputs'].append({'file_id': f'file-{len(self.uploads)}', 'name': name, 'version': version,
                                          'size': len(content), 'mime': 'text/plain', 'sha256': hashlib.sha256(content).hexdigest(),
                                          'acl_version': 1, 'file_version': 1, 'created_at': STAMP})
                selected['version'] += 1
                return await route.fulfill(status=201, json=selected)
            if suffix.startswith('/inputs/') and method == 'DELETE':
                file_id = suffix.removeprefix('/inputs/')
                version = int(parse_qs(parsed.query)['expected_version'][0])
                self.detaches.append((task_id, file_id, version))
                if version != selected['version']:
                    return await route.fulfill(status=409, json={'error': {'code': 'work_version_conflict', 'message': '任务已更新，请刷新后重试'}})
                selected['inputs'] = [file for file in selected['inputs'] if file['file_id'] != file_id]
                selected['version'] += 1
                return await route.fulfill(json=selected)
            if suffix == '/runs' and method == 'POST':
                body = route.request.post_data_json
                self.runs.append(copy.deepcopy(body))
                self.run['resource_id'] = task_id
                selected.update(version=selected['version']+1,
                                current_run_id=None if self.run['status'] == 'completed' else self.run['id'],
                                execution_state='completed' if self.run['status'] == 'completed' else 'running')
                if not selected['goal']:
                    selected.update(goal=body['message'], title=body['message'][:40])
                if not body.get('resume') and not any(item['client_request_id'] == body['client_request_id'] and item['role'] == 'user' for item in selected['messages']):
                    seen = {file_id for message in selected['messages'] for file_id in message.get('input_file_ids', [])}
                    selected['messages'].append({
                        **self.message('user', body),
                        'input_file_ids': [file['file_id'] for file in selected['inputs'] if file['file_id'] not in seen],
                    })
                selected['messages'].append(self.message('assistant', body, self.run))
                return await route.fulfill(status=202, json=self.run)
            if suffix == '/runs/work-run':
                return await route.fulfill(json=self.run)
            if suffix == '/runs/work-run/events':
                return await route.fulfill(content_type='text/event-stream', body='event: snapshot\ndata: '+json.dumps(self.run)+'\n\n')
            if suffix == '/runs/work-run/progress':
                return await route.fulfill(json={key: selected[key] for key in ('execution_state', 'steps', 'artifacts', 'plan')})
            if suffix == '/runs/work-run/cancel':
                self.run.update(status='cancelled', revision=self.run['revision']+1)
                selected.update(current_run_id=None, version=selected['version']+1, execution_state='cancelled')
                if selected['messages']:
                    selected['messages'][-1].update(status='cancelled', content=self.run['text'])
                return await route.fulfill(json=self.run)
            if suffix.endswith('/download'):
                return await route.fulfill(body='name,value\na,42\n', content_type='text/csv')
            if suffix.endswith('/preview'):
                return await route.fulfill(body='<script>not executable</script>\n报告内容', content_type='text/plain')
        await super().respond(route)

    async def open_task(self):
        self.tasks = [self.task]
        await self.page.goto(self.origin+'/work?taskId='+self.task['id'])
        await expect(self.page.get_by_role('heading', name=self.task['title'], exact=True)).to_be_visible()

    async def open_work_history(self):
        await self.page.get_by_role('button', name='工作记录', exact=True).click()
        dialog = self.page.get_by_role('dialog', name='工作记录', exact=True)
        await expect(dialog).to_be_visible()
        return dialog

    async def close_work_history(self):
        dialog = self.page.get_by_role('dialog', name='工作记录', exact=True)
        await dialog.get_by_role('button', name='Close', exact=True).click()
        await expect(dialog).to_be_hidden()

    async def task_action(self, label):
        await self.page.get_by_role('button', name='更多任务操作', exact=True).click()
        await self.page.get_by_role('menuitem', name=label, exact=True).click()

    async def start_work(self, goal='研究目标'):
        await self.page.goto(self.origin+'/work')
        await self.page.get_by_role('textbox', name='工作目标', exact=True).fill(goal)
        await expect(self.page.get_by_role('button', name='开始工作', exact=True)).to_be_enabled()
        await self.page.get_by_role('button', name='开始工作', exact=True).click()
        await expect(self.page.get_by_role('heading', name=goal[:40], exact=True)).to_be_visible()

    async def test_create_selects_model_and_runs_goal_once_without_members(self):
        await self.start_work()
        await expect(self.page.get_by_text('核实后的结论', exact=True)).to_be_visible()
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(len(self.runs), 1)
        self.assertEqual(self.posts[0]['model_id'], 'model-1')
        self.assertEqual(self.posts[0]['skill_slugs'], [])
        self.assertNotIn('allow_code_execution', self.posts[0])
        self.assertNotIn('agent_ids', self.posts[0])
        self.assertNotIn('agent_id', self.runs[0])
        self.assertEqual(self.posts[0]['client_request_id'], self.runs[0]['client_request_id'])
        self.assertEqual(self.runs[0]['message'], '研究目标')

    async def test_initial_task_retries_after_owner_execution_slot_is_busy(self):
        attempts = []
        reason = '你已有一个任务正在执行，请等待完成或先停止'

        async def admit(route):
            attempts.append(route.request.post_data_json)
            if len(attempts) == 1:
                await route.fulfill(status=409, json={'error': {'code': 'work_busy', 'message': reason}})
            else:
                await self.respond(route)

        await self.page.route('**/api/work/tasks/task-1/runs', admit)
        await self.start_work('请你查一下明天的天气')
        await expect(self.page.get_by_text(reason, exact=True)).to_be_visible()
        await expect(self.page.get_by_text('目标已保存，尚未执行', exact=True)).to_have_count(0)
        await self.page.get_by_role('button', name='继续执行', exact=True).click()
        await expect(self.page.get_by_text('核实后的结论', exact=True)).to_be_visible()
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(attempts, [attempts[0], attempts[0]])

    async def test_drop_creates_one_draft_and_paste_appends_to_same_task(self):
        await self.page.goto(self.origin + '/work')
        goal = self.page.get_by_role('textbox', name='工作目标', exact=True)
        await expect(self.page.get_by_role('button', name='添加附件或技能')).to_be_enabled()
        await goal.press('/')
        picker = self.page.locator('.skill-picker-panel')
        await picker.get_by_role('option', name='文档制作', exact=True).click()
        await picker.get_by_role('button', name='收起技能选择', exact=True).click()
        await goal.fill('核对金额')
        welcome = self.page.locator('.work-empty-state__welcome')
        self.assertTrue(await transfer(welcome, 'drop', 'a.csv', 'b.csv'))
        composer = self.page.locator('.work-composer')
        await expect(composer.get_by_role('button', name='查看附件：b.csv')).to_be_visible()
        message = self.page.get_by_role('textbox', name='工作消息', exact=True)
        await expect(message).to_have_value('核对金额')
        await expect(composer.get_by_role('button', name='移除技能：文档制作')).to_be_visible()
        self.assertTrue(await transfer(message, 'paste', 'c.txt'))
        await expect(composer.get_by_role('button', name='查看附件：c.txt')).to_be_visible()
        self.assertTrue(await transfer(self.page.locator('.work-timeline'), 'drop', 'd.txt'))
        await expect(composer.get_by_role('button', name='查看附件：d.txt')).to_be_visible()
        self.assertEqual([name for name, _ in self.uploads], ['a.csv', 'b.csv', 'c.txt', 'd.txt'])
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.runs, [])
        await self.page.get_by_role('button', name='发送', exact=True).click()
        await expect(self.page.get_by_text('核实后的结论', exact=True)).to_be_visible()
        self.assertEqual(self.runs[0]['message'], '核对金额')
        self.assertEqual(self.runs[0]['skill_slugs'], ['documents'])

    async def test_waiting_question_blocks_file_drop_and_paste(self):
        await self.open_question({'kind': 'input', 'question': '选择哪个月份？'})
        message = self.page.get_by_role('textbox', name='工作消息', exact=True)
        await message.fill('本月')
        self.assertTrue(await transfer(message, 'drop', 'a.csv'))
        self.assertTrue(await transfer(message, 'paste', 'b.csv'))
        await expect(message).to_have_value('本月')
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.runs, [])

    async def test_upload_first_creates_draft_then_uses_refreshed_version(self):
        admitted, release = asyncio.Event(), asyncio.Event()

        async def held(route):
            admitted.set()
            await release.wait()
            await self.respond(route)

        await self.page.goto(self.origin+'/work')
        await expect(self.page.get_by_role('button', name='添加附件或技能', exact=True)).to_be_enabled()
        goal = self.page.get_by_role('textbox', name='工作目标', exact=True)
        await expect(goal).to_have_attribute('placeholder', '发送消息或开始任务… / 使用技能 @ 添加资料')
        async with self.page.expect_file_chooser() as chooser:
            await goal.press('@')
        await (await chooser.value).set_files({'name': 'data.csv', 'mimeType': 'text/csv', 'buffer': b'amount\n42\n'})
        await expect(self.page.get_by_role('heading', name='新任务', exact=True)).to_be_visible()
        attachment = self.page.get_by_role('button', name='查看附件：data.csv', exact=True)
        await expect(self.page.locator('.work-composer').get_by_text('data.csv', exact=True)).to_be_visible()
        self.assertEqual(self.posts[0]['goal'], '')
        self.assertEqual(self.runs, [])
        message = self.page.get_by_role('textbox', name='工作消息', exact=True)
        await message.fill('核对金额并给出结果')
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs', held)
        await self.page.get_by_role('button', name='发送', exact=True).click()
        try:
            await asyncio.wait_for(admitted.wait(), 3)
            await expect(self.page.locator('.work-composer .attachment-card')).to_have_count(0)
            await expect(self.page.locator('.work-message.user').get_by_text('data.csv', exact=True)).to_be_visible()
        finally:
            release.set()
        await expect(self.page.get_by_text('核实后的结论', exact=True)).to_be_visible()
        self.assertEqual(self.runs[0]['expected_version'], 2)
        self.assertNotEqual(self.runs[0]['client_request_id'], self.posts[0]['client_request_id'])
        await self.page.reload()
        await expect(attachment).to_be_visible()
        await expect(self.page.locator('.work-composer .attachment-card')).to_have_count(0)

    async def test_batch_upload_continues_and_reuses_failed_files_request_id(self):
        attempts = []

        async def upload(route):
            params = parse_qs(urlparse(route.request.url).query)
            name, request_id = params['filename'][0], params['request_id'][0]
            previous = list(attempts)
            attempts.append((name, request_id))
            if name == 'retry.txt' and not previous:
                return await route.abort('failed')
            return await self.respond(route)

        await self.page.route('**/api/work/tasks/task-1/files?*', upload)
        await self.open_task()
        await self.page.get_by_label('选择工作资料', exact=True).set_input_files([
            {'name': 'retry.txt', 'mimeType': 'text/plain', 'buffer': b'first'},
            {'name': 'good.txt', 'mimeType': 'text/plain', 'buffer': b'second'},
        ])
        composer = self.page.locator('.work-composer')
        await expect(composer.get_by_role('button', name='查看附件：good.txt')).to_be_visible()
        await expect(composer).to_contain_text('上传结果待确认')
        await composer.get_by_role('button', name='重新上传', exact=True).click()
        await expect(composer.get_by_role('button', name='查看附件：retry.txt')).to_be_visible()
        self.assertEqual([name for name, _ in attempts], ['retry.txt', 'good.txt', 'retry.txt'])
        self.assertEqual(attempts[0][1], attempts[2][1])

    async def test_submitting_places_question_in_timeline_and_clears_input_immediately(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def held(route):
            entered.set()
            await release.wait()
            await self.respond(route)
        await self.open_task()
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs', held)
        text = self.page.get_by_role('textbox', name='工作消息', exact=True)
        await text.fill('请处理我的资料')
        await self.page.get_by_role('button', name='发送', exact=True).click()
        try:
            await asyncio.wait_for(entered.wait(), 3)
            await expect(text).to_have_value('')
            await expect(self.page.locator('.work-message.user')).to_contain_text('请处理我的资料')
        finally:
            release.set()
        await expect(self.page.get_by_text('核实后的结论', exact=True)).to_be_visible()

    async def test_history_compact_rows_keep_goal_in_tooltip_and_one_column_modal(self):
        self.task.update(title='有明确目标的工作记录', goal='核对资料并制作成果。'*20)
        self.tasks = [self.task, {**copy.deepcopy(self.task), 'id': 'task-2', 'title': '正在执行的记录', 'current_run_id': 'run-2'}]
        await self.page.goto(self.origin+'/work')
        dialog = await self.open_work_history()
        cards = dialog.locator('.recent-work__item.history-record')
        await expect(cards).to_have_count(2)
        await expect(cards.first.get_by_role('button').first).to_have_attribute('title', self.task['title']+'\n'+self.task['goal'])
        await expect(cards.nth(1)).to_contain_text('正在执行')
        first, second = await cards.evaluate_all('(nodes)=>nodes.map(node=>node.getBoundingClientRect().toJSON())')
        self.assertAlmostEqual(first['x'], second['x'], delta=1)
        self.assertGreaterEqual(second['y'], first['y']+first['height'])
        self.assertLessEqual((await dialog.locator('.ant-modal-content').bounding_box())['width'], 622)

    async def test_history_search_updates_once_without_duplicate_value_handlers(self):
        warnings = []
        searches = []
        self.page.on('console', lambda message: warnings.append(message.text) if '[Vue warn]' in message.text else None)
        self.page.on('request', lambda request: searches.append(parse_qs(urlparse(request.url).query).get('search', [''])[0])
                     if urlparse(request.url).path == '/api/work/tasks' and 'search=' in request.url else None)
        await self.open_task()
        dialog = await self.open_work_history()
        search = dialog.get_by_role('textbox', name='搜索最近工作', exact=True)
        await search.fill('报告')
        await asyncio.sleep(0.5)
        self.assertEqual(searches.count('报告'), 1)
        await search.fill('')
        await asyncio.sleep(0.1)
        self.assertFalse(any('onUpdate:value' in message for message in warnings), warnings)

    async def test_history_modal_preserves_new_goal_and_current_message_drafts(self):
        await self.page.goto(self.origin+'/work')
        goal = self.page.get_by_role('textbox', name='工作目标', exact=True)
        await goal.fill('暂未发送的目标')
        await self.open_work_history()
        await self.close_work_history()
        await expect(goal).to_have_value('暂未发送的目标')
        await self.open_task()
        text = self.page.get_by_role('textbox', name='工作消息', exact=True)
        await text.fill('暂未发送的修改要求')
        await self.open_work_history()
        await self.close_work_history()
        await expect(text).to_have_value('暂未发送的修改要求')

    async def test_legacy_task_is_read_only_and_does_not_restore_old_preparation(self):
        self.task.update(mode='legacy', configuration=None, model_id=None, preparation_id='old-preparation', current_run_id='old-run')
        requests=[]
        self.page.on('request', lambda request: requests.append(urlparse(request.url).path))
        await self.open_task()
        await expect(self.page.get_by_text('历史任务仅供查看，新建任务可自动规划并处理资料。', exact=True)).to_be_visible()
        await expect(self.page.get_by_role('textbox', name='工作消息', exact=True)).to_have_count(0)
        await expect(self.page.get_by_role('button', name='停止', exact=True)).to_have_count(0)
        self.assertFalse(any('/knowledge/preparations/' in path for path in requests))
        self.assertFalse(any('/runs/old-run' in path for path in requests))

    async def test_skill_entry_groups_searches_and_selects_without_a_resource_dialog(self):
        self.available_skills[0]['source'] = 'platform'
        await self.page.goto(self.origin+'/work')
        await expect(self.page.get_by_role('button', name='资源与能力', exact=True)).to_have_count(0)
        await expect(self.page.locator('.model-select')).to_be_visible()
        await expect(self.page.get_by_role('combobox', name='执行模式')).to_have_count(0)
        await self.page.get_by_role('textbox', name='工作目标', exact=True).press('/')
        picker = self.page.locator('.skill-picker-panel')
        await expect(picker.get_by_text('平台技能', exact=True)).to_be_visible()
        await expect(picker.get_by_text('我的技能', exact=True)).to_be_visible()
        search = picker.get_by_role('combobox', name='搜索技能', exact=True)
        await search.fill('报告')
        await expect(picker.get_by_role('option')).to_have_count(1)
        await picker.get_by_role('option', name='报告检查', exact=True).click()
        await search.fill('')
        await picker.get_by_role('option', name='文档制作', exact=True).click()
        await expect(self.page.get_by_role('button', name='移除技能：报告检查', exact=True)).to_be_visible()
        await picker.get_by_role('button', name='收起技能选择', exact=True).click()
        await expect(self.page.get_by_role('switch', name='文件处理与代码执行', exact=True)).to_have_count(0)
        await self.page.get_by_role('textbox', name='工作目标', exact=True).fill('制作报告')
        await self.page.get_by_role('button', name='开始工作', exact=True).click()
        await expect(self.page.get_by_text('核实后的结论', exact=True)).to_be_visible()
        self.assertNotIn('allow_code_execution', self.posts[0])
        self.assertEqual(self.posts[0]['skill_slugs'], ['report-check', 'documents'])
        self.assertNotIn('skill_slugs', self.runs[0])
        self.assertEqual(self.task['configuration']['skill_slugs'], ['report-check', 'documents'])
        await expect(self.page.get_by_role('button', name=re.compile('^移除技能：'))).to_have_count(0)
        await expect(self.page.get_by_role('combobox', name='执行模式')).to_have_count(0)

    async def test_task_skill_choice_is_per_turn_and_clears_after_send(self):
        self.task['configuration']['skill_slugs'] = ['documents']
        await self.open_task()
        text = self.page.get_by_role('textbox', name='工作消息', exact=True)
        await expect(text).to_have_attribute('placeholder', '发送消息或开始任务… / 使用技能 @ 添加资料')
        await text.fill('请查看 demo')
        await text.press('/')
        await text.press('a')
        await text.press('@')
        await text.press('b')
        await expect(text).to_have_value('请查看 demo/a@b')
        await text.fill('尚未发送的修改要求 ')
        async with self.page.expect_file_chooser() as chooser:
            await text.press('@')
        await (await chooser.value).set_files([])
        await expect(text).to_have_value('尚未发送的修改要求 ')
        await expect(self.page.get_by_role('button', name='移除技能：文档制作', exact=True)).to_have_count(0)
        await text.press('/')
        picker = self.page.locator('.skill-picker-panel')
        await picker.get_by_role('option', name='报告检查', exact=True).click()
        await picker.get_by_role('option', name='文档制作', exact=True).click()
        await expect(self.page.get_by_role('button', name='移除技能：报告检查', exact=True)).to_be_visible()
        await picker.get_by_role('button', name='收起技能选择', exact=True).click()
        await self.page.get_by_role('button', name='移除技能：文档制作', exact=True).click()
        await expect(text).to_have_value('尚未发送的修改要求 ')
        await self.page.get_by_role('button', name='发送', exact=True).click()
        await expect(self.page.get_by_text('核实后的结论', exact=True)).to_be_visible()
        await expect(self.page.get_by_role('button', name='移除技能：报告检查', exact=True)).to_have_count(0)
        self.assertEqual(self.runs[0]['skill_slugs'], ['report-check'])
        self.assertEqual(self.posts, [])
        await text.fill('继续核对')
        await self.page.get_by_role('button', name='发送', exact=True).click()
        await expect(self.page.get_by_text('继续核对', exact=True)).to_be_visible()
        self.assertEqual(self.runs[1]['skill_slugs'], [])
        self.assertEqual(self.task['configuration']['skill_slugs'], ['documents'])
        await expect(self.page.get_by_role('combobox', name='执行模式')).to_have_count(0)

    async def test_refused_turn_restores_message_and_selected_skills(self):
        async def refuse(route):
            await route.fulfill(status=422, json={'error': {'code': 'skill_unavailable', 'message': '技能已停用'}})

        await self.page.route('**/api/work/tasks/task-1/runs', refuse)
        await self.open_task()
        text = self.page.get_by_role('textbox', name='工作消息', exact=True)
        await text.fill('修改报告')
        await self.page.get_by_role('button', name='添加附件或技能', exact=True).click()
        picker = self.page.locator('.skill-picker-panel')
        await picker.get_by_role('option', name='文档制作', exact=True).click()
        await picker.get_by_role('button', name='收起技能选择', exact=True).click()
        await self.page.get_by_role('button', name='发送', exact=True).click()
        await expect(self.page.get_by_text('技能已停用', exact=True)).to_be_visible()
        await expect(text).to_have_value('修改报告')
        await expect(self.page.get_by_role('button', name='移除技能：文档制作', exact=True)).to_be_visible()

    async def test_skill_limit_and_mobile_layout_keep_the_composer_usable(self):
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        await self.page.goto(self.origin+'/work')
        await self.page.get_by_role('button', name='添加附件或技能', exact=True).click()
        picker = self.page.locator('.skill-picker-panel')
        for name in ['文档制作', '表格分析', '图表制作', '会议纪要', '数据核对', '报告检查']:
            await picker.get_by_role('option', name=name, exact=True).click()
        await expect(picker.get_by_text('已选 5 / 5', exact=True)).to_be_visible()
        await expect(self.page.get_by_role('button', name=re.compile('^移除技能：'))).to_have_count(5)
        await picker.get_by_role('combobox', name='搜索技能', exact=True).press('Escape')
        await expect(picker).to_have_count(0)
        self.assertFalse(await self.page.evaluate('document.documentElement.scrollWidth > window.innerWidth'))
        await expect(self.page.get_by_role('button', name='添加附件或技能', exact=True)).to_be_visible()

    async def test_running_tool_is_visible_without_expanding_nested_records(self):
        self.task.update(current_run_id='work-run', execution_state='queued')
        self.run.update(status='running', text='', revision=1)
        self.task['messages'] = [self.message('assistant', {'client_request_id':'progress-intent'}, self.run)]
        self.task['messages'][0]['usage'] = {'status': 'pending'}
        steps = [{
            'id':'step-python', 'run_id':'work-run', 'action_id':'call-python', 'kind':'tool',
            'name':'run_python', 'status':'running', 'summary':'正在绘制图片',
            'details':{'arguments':{'code':'print("drawing")','packages':['opencv-python-headless']}},
            'result':None, 'created_at':STAMP, 'updated_at':STAMP,
        }]
        details, progress_reads = [], []
        progress_started, release_progress = asyncio.Event(), asyncio.Event()
        observed = 0

        async def read_detail(route):
            details.append(route.request.url)
            await self.respond(route)

        async def read_progress(route):
            progress_reads.append(route.request.url)
            if len(progress_reads) == 1:
                progress_started.set()
                await release_progress.wait()
                await route.fulfill(json={'execution_state': 'queued', 'steps': [], 'artifacts': [], 'plan': []})
            else:
                await self.respond(route)

        async def snapshots(route):
            nonlocal observed
            observed += 1
            if observed == 1:
                update = {**self.run, 'revision': 2, 'projection_seq': 3}
            else:
                await progress_started.wait()
                self.task['steps'] = steps
                self.task['execution_state'] = 'running'
                update = {**self.run, 'revision': 3, 'projection_seq': 4, 'text': '阶段进度已更新'}
            await route.fulfill(content_type='text/event-stream', body='event: snapshot\ndata: '+json.dumps(update)+'\n\n')

        await self.page.route(self.origin+'/api/work/tasks/task-1', read_detail)
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs/work-run/events', snapshots)
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs/work-run/progress', read_progress)
        try:
            await self.open_task()
            await expect(self.page.get_by_text('阶段进度已更新', exact=True)).to_be_visible()
            self.assertEqual(len(progress_reads), 1)
        finally:
            release_progress.set()
        progress=self.page.get_by_role('region',name='任务进度',exact=True)
        toggle = progress.get_by_role('button', name=re.compile('正在绘制图片'))
        await expect(toggle).to_have_attribute('aria-expanded', 'false')
        await expect(progress.get_by_text('run_python',exact=True)).to_have_count(0)
        await toggle.click()
        await expect(progress.get_by_text('run_python',exact=True)).to_be_visible()
        await expect(progress.get_by_text('正在绘制图片',exact=True)).to_be_visible()
        await expect(progress.get_by_text('正在执行',exact=True)).to_be_visible()
        await progress.get_by_text('查看处理代码',exact=True).click()
        await expect(progress.get_by_text('print("drawing")',exact=True)).to_be_visible()
        self.assertEqual(len(details), 1)
        self.assertEqual(len(progress_reads), 2)

    async def test_lost_admission_confirms_original_key_and_version(self):
        posted=[]
        async def admission(route):
            posted.append(copy.deepcopy(route.request.post_data_json))
            if len(posted)==1:
                return await route.fulfill(status=503,json={'error':{'code':'unavailable','message':'结果尚未确认'}})
            await self.respond(route)
        await self.open_task()
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs',admission)
        await self.page.get_by_role('textbox',name='工作消息',exact=True).fill('请处理文件')
        await self.page.get_by_role('button',name='发送',exact=True).click()
        await self.page.get_by_role('button',name='确认原请求',exact=True).click()
        await expect(self.page.get_by_text('核实后的结论',exact=True)).to_be_visible()
        self.assertEqual(posted[0],posted[1])

    async def test_stop_deduplicates_and_waits_for_acknowledgement(self):
        self.task['current_run_id']='work-run'
        self.run.update(status='running',revision=1)
        held,release=asyncio.Event(),asyncio.Event()
        calls=[]
        async def stop(route):
            calls.append(route.request.url);held.set();await release.wait();await self.respond(route)
        await self.open_task()
        await self.page.route(self.origin+'/api/work/tasks/task-1/runs/work-run/cancel',stop)
        button=self.page.get_by_role('button',name='停止',exact=True)
        await button.click()
        try:
            await asyncio.wait_for(held.wait(),3)
            await expect(button).to_be_disabled()
            await expect(self.page.get_by_role('textbox',name='工作消息',exact=True)).to_be_disabled()
            self.assertEqual(len(calls),1)
        finally:release.set()
        await expect(self.page.get_by_role('textbox',name='工作消息',exact=True)).to_be_enabled()

    async def test_late_detail_cannot_replace_new_task_page(self):
        entered,release=asyncio.Event(),asyncio.Event()
        async def delayed(route):
            entered.set();await release.wait();await route.fulfill(json=self.task)
        await self.page.route(self.origin+'/api/work/tasks/task-1',delayed)
        await self.page.goto(self.origin+'/work?taskId=task-1')
        await asyncio.wait_for(entered.wait(),3)
        await self.page.get_by_role('button',name='新建工作',exact=True).click()
        release.set()
        await expect(self.page.get_by_role('textbox',name='工作目标',exact=True)).to_be_visible()
        await expect(self.page.get_by_role('heading',name='研究目标',exact=True)).to_have_count(0)

    async def test_task_resources_and_results_fit_mobile_drawer(self):
        await self.page.set_viewport_size({'width':390,'height':844})
        await self.open_task()
        await self.page.get_by_role('button',name='查看资料与成果',exact=True).click()
        drawer=self.page.locator('.ant-drawer-open .ant-drawer-content')
        await expect(drawer.get_by_text('资料与成果',exact=True).first).to_be_visible()
        size=await self.page.evaluate('({width:innerWidth,scroll:document.documentElement.scrollWidth})')
        self.assertLessEqual(size['scroll'],size['width']+1)

    async def test_model_progress_is_one_line_without_empty_message_chrome(self):
        self.task.update(execution_state='running', current_run_id='work-run')
        self.run.update(status='running', text='', revision=1)
        self.task['messages'] = [self.message('assistant', {'client_request_id':'model-progress'}, self.run)]
        self.task['steps'] = [{'id':'step-1','run_id':'work-run','action_id':'a','kind':'model',
            'name':'agent','status':'running','summary':'分析与规划','details':{},'result':None,
            'created_at':STAMP,'updated_at':STAMP}]
        await self.open_task()
        progress = self.page.get_by_role('region', name='任务进度', exact=True)
        await expect(progress.get_by_text('正在分析与规划')).to_be_visible()
        await expect(progress.locator('.work-progress__toggle')).to_have_count(1)
        await expect(self.page.locator('.work-message.assistant .typing-indicator, .work-message.assistant .message-actions')).to_have_count(0)
        await expect(progress.locator('.work-progress__steps')).to_have_count(0)
        await progress.get_by_role('button').click()
        await expect(progress.get_by_text('分析与规划', exact=True)).to_have_count(1)
        await expect(progress.get_by_text('正在执行',exact=True)).to_be_visible()
        await progress.get_by_role('button').click()
        await expect(progress.locator('.work-progress__steps')).to_have_count(0)

    async def test_history_groups_continuations_and_recovers_only_summary_retries(self):
        self.task['execution_state'] = 'completed'
        for index, run_id in enumerate(['first', 'review', 'resume', 'work-run']):
            body = {'client_request_id': run_id, 'message': f'需求 {index + 1}'}
            if run_id != 'resume':
                self.task['messages'].append(self.message('user', body))
            reply = self.message('assistant', body, dict(self.run, id=run_id, text=f'结果 {index + 1}'))
            reply['resumed'] = run_id == 'resume'
            self.task['messages'].append(reply)
        for i, (rid, kind, name, status, summary, result) in enumerate([
            ('first', 'model', 'summary', 'failed', '历史摘要达到输出上限，原文已保留', {}),
            ('first', 'model', 'summary', 'succeeded', '', {}),
            ('first', 'model', 'agent', 'succeeded', '', {}),
            ('review', 'approval', 'tool_approval', 'completed', '', {'resume_run_id': 'resume'}),
            ('resume', 'tool', 'run_python', 'succeeded', '处理汇总数据', {}),
            ('work-run', 'model', 'agent', 'failed', '模型调用未完成', {}),
        ]):
            self.task['steps'].append(dict(
                id=str(i), run_id=rid, action_id=str(i), kind=kind, name=name, status=status,
                summary=summary, details={}, result=result, created_at=STAMP, updated_at='2026-11-17T12:00:02Z'))
        await self.open_task()
        panels = self.page.get_by_role('region', name='任务进度', exact=True)
        await expect(panels).to_have_count(3)
        await expect(panels.locator('li')).to_have_count(0)
        await expect(panels.first).to_contain_text('3 步')
        await expect(panels.first).to_contain_text('已自动恢复')
        await expect(panels.first).not_to_contain_text('项异常')
        await expect(panels.last).to_contain_text('1 项异常')
        middle = panels.nth(1)
        await middle.get_by_role('button', name=re.compile('2 步')).click()
        await expect(middle).to_contain_text('1 次工具调用')
        await expect(middle.get_by_text('处理汇总数据')).to_be_visible()
        await expect(middle.get_by_text('操作确认')).to_be_visible()
        await panels.first.locator('button').first.click()
        await expect(panels.first).not_to_contain_text('达到输出上限')
        await expect(panels.first.locator('li')).to_have_count(3)
        await expect(panels.last.locator('li')).to_have_count(0)
        await self.page.reload()
        await expect(panels).to_have_count(3)
        await expect(panels.locator('li')).to_have_count(0)

    async def test_old_run_history_loads_only_on_demand_and_can_retry(self):
        self.task['execution_state'] = 'completed'
        for rid in ('older', 'work-run'):
            data = {'client_request_id': rid, 'message': '查询'}
            self.task['messages'].append(self.message('user', data))
            reply = self.message('assistant', data, dict(self.run, id=rid))
            reply.update(step_count=2 if rid == 'older' else 1, tool_count=1)
            self.task['messages'].append(reply)
        def step(rid, identifier):
            return dict(id=identifier, run_id=rid, action_id=identifier, kind='tool', name='list_inputs',
                        status='succeeded', summary=identifier, details={}, result={}, created_at=STAMP, updated_at=STAMP)
        self.task['steps'] = [step('older', 'second'), step('work-run', 'third')]
        reads = []
        async def history(route):
            reads.append(parse_qs(urlparse(route.request.url).query))
            if len(reads) == 1:
                return await route.fulfill(status=503, json={})
            return await route.fulfill(json=[dict(step('older', 'first'), kind='model', name='agent')])
        await self.page.route(self.origin + '/api/work/tasks/task-1/runs/older/steps*', history)
        await self.open_task()
        panels = self.page.get_by_role('region', name='任务进度', exact=True)
        await expect(panels).to_have_count(2)
        self.assertEqual(reads, [])
        toggle = panels.first.get_by_role('button', name=re.compile('2 步'))
        await toggle.click()
        await panels.first.get_by_text('加载失败，点击重试').click()
        await expect(panels.first.locator('li')).to_have_count(2)
        await expect(panels.first.locator('li').first).to_contain_text('分析与规划')
        await expect(panels.first).not_to_contain_text('third')
        await toggle.click()
        await toggle.click()
        await expect(panels.first.locator('li')).to_have_count(2)
        self.assertEqual(reads, [{'before': ['second']}] * 2)

    async def test_interaction_timeline_includes_linked_runs_only(self):
        self.task['execution_state'] = 'completed'
        body = {'client_request_id':'resume-request','message':'十一月'}
        self.task['messages'] = [self.message('user',body), self.message('assistant',body,self.run)]
        self.task['steps'] = [
            {'id':str(i),'run_id':run,'action_id':str(i),'kind':kind,'name':name,
             'status':'completed','summary':'','details':{},'result':result,
             'created_at':STAMP,'updated_at':'2026-11-17T12:00:01.400Z'}
            for i,(run,kind,name,result) in enumerate([
                ('unrelated','tool','read_sheet',None),
                ('before','tool','list_inputs',None),
                ('before','question','ask_user',{'resume_run_id':'middle'}),
                ('middle','approval','tool_approval',{'resume_run_id':'work-run'}),
                ('work-run','model','final',None),
            ])
        ]
        await self.open_task()
        progress=self.page.get_by_role('region',name='任务进度')
        await progress.get_by_role('button', name=re.compile('4 步')).click()
        await expect(progress.locator('.work-progress__steps li')).to_have_count(4)
        await expect(progress.get_by_text('查看任务资料')).to_be_visible()
        await expect(progress.get_by_text('读取表格')).to_have_count(0)
        await expect(progress.get_by_text('等待 1.4 秒',exact=True)).to_have_count(2)
        await expect(progress.get_by_text('1.4 秒',exact=True)).to_have_count(2)

    async def test_flow_can_filter_problems_and_restore_all_steps(self):
        original = {'client_request_id':'flow-request', 'message':'查询天气'}
        self.task.update(execution_state='completed', messages=[
            self.message('user',original), self.message('assistant',original,self.run)])
        events = [
            ('model', 'agent', 'succeeded', None),
            ('tool', 'web_search', 'failed', {'error': {'message':'搜索服务暂时不可用'}}),
            ('model', 'agent', 'succeeded', None),
            ('tool', 'web_search', 'succeeded', {'data':{'query':'贵阳天气','results':[{},{}]}}),
            ('model', 'agent', 'succeeded', None),
        ]
        self.task['steps'] = [
            {'id':str(i),'action_id':str(i),'run_id':'work-run','kind':kind,'name':name,
             'status':status,'summary':'','details':{},'result':result,
             'created_at':STAMP,'updated_at':'2026-11-17T12:00:01.400Z'}
            for i,(kind,name,status,result) in enumerate(events)
        ]
        await self.open_task()
        panel = self.page.get_by_role('region', name='任务进度')
        await expect(panel.get_by_text('1 项异常')).to_be_visible()
        await expect(panel.get_by_text('2 次工具调用')).to_be_visible()
        await panel.get_by_text('执行记录',exact=True).click()
        await expect(panel.get_by_text('贵阳天气 · 2 条结果')).to_be_visible()
        await expect(panel.get_by_text('整理搜索结果',exact=True)).to_be_visible()
        await panel.get_by_role('button',name='只看异常').click()
        await expect(panel.locator('.work-progress__steps li')).to_have_count(1)
        await expect(panel.get_by_text('搜索服务暂时不可用')).to_be_visible()
        await self.page.set_viewport_size({'width':320, 'height':700})
        title = panel.locator('.work-progress__heading')
        self.assertTrue(await title.evaluate('(el)=>el.scrollWidth <= el.clientWidth + 1'))
        await expect(self.page.get_by_role('button', name='小助手', exact=True)).to_be_hidden()
        await panel.get_by_role('button',name='查看全部步骤').click()
        await expect(panel.locator('.work-progress__steps li')).to_have_count(5)
        await self.page.set_viewport_size({'width':360, 'height':740})
        self.assertFalse(await panel.evaluate('(el)=>el.scrollWidth > el.clientWidth + 1'))
        await panel.locator('.work-progress__toggle').click()
        await expect(self.page.get_by_role('button', name='小助手', exact=True)).to_be_visible()

    async def test_flow_user_decision_and_plan_remain_distinct(self):
        original = {'client_request_id':'decision', 'message':'分析销售变化'}
        self.task.update(execution_state='completed', messages=[
            self.message('user',original), self.message('assistant',original,self.run)],
            plan=[{'content':'核对销售明细','status':'completed'}])
        self.task['steps'] = [
            {'id':'dialog','action_id':'dialog','run_id':'work-run','kind':'question',
             'name':'ask_user','status':'completed','summary':'用户已回复',
             'details':{'question':{'question':'按哪个地区汇总？','reason':'数据包含多个省份'}},
             'result':{'answer':{'choices':['贵州','云南'],'text':'分别统计'}},
             'created_at':STAMP,'updated_at':'2026-11-17T12:00:07.000Z'}
        ]
        await self.open_task()
        panel = self.page.get_by_role('region', name='任务进度')
        await panel.get_by_text('执行记录',exact=True).click()
        await expect(panel.get_by_text('你的回复 · 贵州、云南 · 分别统计',exact=False)).to_be_visible()
        await expect(panel.get_by_text('等待 7.0 秒',exact=True)).to_be_visible()
        await panel.locator('.work-progress__plan summary').click()
        await expect(panel.get_by_text('核对销售明细',exact=True)).to_be_visible()
        await expect(panel.get_by_role('button', name='只看异常')).to_have_count(0)

    async def test_execution_log_uses_actual_result_and_hides_internal_snapshot_fields(self):
        self.task['steps']=[{'id':'step-1','run_id':'work-run','action_id':'a','kind':'tool','name':'run_python','status':'succeeded','summary':'已经核对记录数','details':{'arguments_fingerprint':'hidden-fingerprint','arguments':{'code':'print(42)'}},'result':{'success':True,'data':{'stdout':'真实计算结果 42','stderr':''},'_workspace_files':[{'file_id':'hidden-snapshot'}]},'created_at':STAMP,'updated_at':STAMP}]
        body = {'client_request_id': 'original', 'message': '请核对资料'}
        self.task['messages'].append(self.message('user', body))
        self.task['messages'].append(self.message('assistant', body, self.run))
        await self.open_task()
        assistant = self.page.locator('.work-message.assistant')
        await expect(assistant.get_by_role('region', name='任务进度', exact=True)).to_be_visible()
        await assistant.get_by_text('执行记录',exact=True).click()
        await expect(assistant.locator('.work-progress__steps li')).to_have_count(1)
        await expect(self.page.get_by_text('真实计算结果 42',exact=True)).to_be_visible()
        await expect(self.page.get_by_text('hidden-fingerprint',exact=False)).to_have_count(0)
        await expect(self.page.get_by_text('hidden-snapshot',exact=False)).to_have_count(0)

    async def test_execution_log_distinguishes_snapshot_failure_from_command_result(self):
        self.task['steps'] = [{
            'id': 'step-1', 'run_id': 'work-run', 'action_id': 'command', 'kind': 'tool',
            'name': 'run_python', 'status': 'unknown', 'summary': '保存暂不可用',
            'details': {'arguments': {'code': 'print(42)'}},
            'result': {
                'success': False,
                'data': {'exit_code': 0, 'stdout': '命令输出 42', 'stderr': ''},
                'snapshot': {'status': 'failed'},
                'error': {'code': 'storage_unavailable', 'message': '保存暂不可用'},
            },
            'created_at': STAMP, 'updated_at': STAMP,
        }]
        body = {'client_request_id': 'original', 'message': '核对资料'}
        self.task['messages'].append(self.message('user', body))
        self.task['messages'].append(self.message('assistant', body, self.run))
        await self.open_task()
        await self.page.locator('.work-message.assistant').get_by_text('执行记录', exact=True).click()
        await expect(self.page.locator('.work-progress__toggle')).to_have_attribute('aria-expanded', 'true')
        for text in ('命令退出码：0', '命令输出 42', '工作现场保存失败：保存暂不可用'):
            await expect(self.page.get_by_text(text, exact=False)).to_be_visible()

    async def test_reopen_and_archive_use_task_version(self):
        self.task['status']='completed'
        await self.open_task()
        await self.task_action('重新打开')
        await expect(self.page.get_by_role('textbox',name='工作消息',exact=True)).to_be_enabled()
        self.assertEqual(self.posts[-1]['expected_version'],1)
        history = await self.open_work_history()
        menu = history.locator('.recent-work__item').get_by_role('button', name='更多操作', exact=True)
        await menu.click()
        await self.page.get_by_role('menuitem', name='归档', exact=True).click()
        await expect(history.get_by_text('暂无工作', exact=True)).to_be_visible()
        self.assertEqual(self.posts[-1], {'expected_version': 2, 'status': 'archived'})
        await history.locator('label').filter(has_text='已归档').click()
        await expect(history.get_by_role('button', name='查看记录：研究目标', exact=True)).to_be_visible()
        await self.close_work_history()
        await expect(self.page.get_by_text('任务已归档，资料和成果继续保留。', exact=True)).to_be_visible()
        history = await self.open_work_history()
        await menu.click()
        await self.page.get_by_role('menuitem', name='取消归档并重新打开', exact=True).click()
        await expect(history.get_by_text('暂无已归档工作', exact=True)).to_be_visible()
        await self.close_work_history()
        await expect(self.page.get_by_role('textbox', name='工作消息', exact=True)).to_be_enabled()
        self.assertEqual(self.posts[-1], {'expected_version': 3, 'status': 'active'})

    async def test_draft_inputs_can_be_removed_from_drawer_and_composer(self):
        await self.open_task()
        picker = self.page.get_by_label('选择工作资料', exact=True)
        await picker.set_input_files([
            {'name': 'draft.txt', 'mimeType': 'text/plain', 'buffer': b'draft'},
            {'name': 'extra.txt', 'mimeType': 'text/plain', 'buffer': b'extra'},
        ])
        extra = self.page.get_by_role('button', name='移除附件：extra.txt', exact=True)
        await expect(extra).to_be_enabled()
        await self.page.get_by_role('button', name='查看资料与成果', exact=True).click()
        drawer = self.page.locator('.ant-drawer-open .ant-drawer-content')
        await drawer.get_by_role('button', name='移除资料：draft.txt', exact=True).click()
        dialog = self.page.locator('.ant-modal-confirm')
        await dialog.get_by_role('button', name=re.compile(r'^确\s*定$')).click()
        await expect(drawer.get_by_text('draft.txt', exact=True)).to_have_count(0)
        await expect(drawer.get_by_text('extra.txt', exact=True)).to_be_visible()
        await drawer.locator('.ant-drawer-close').click()
        await extra.click()
        await dialog.get_by_role('button', name=re.compile(r'^确\s*定$')).click()
        await expect(extra).to_have_count(0)
        self.assertEqual(self.detaches, [('task-1', 'file-1', 3), ('task-1', 'file-2', 4)])

    async def test_ime_enter_does_not_send_a_work_message(self):
        await self.open_task()
        text=self.page.get_by_role('textbox',name='工作消息',exact=True)
        await text.fill('尚在输入')
        await text.dispatch_event('keydown',{'key':'Enter','code':'Enter','isComposing':True})
        await expect(text).to_have_value('尚在输入')
        self.assertEqual(self.runs,[])

    async def test_direct_task_link_keeps_chat_and_workspace_independent(self):
        await self.open_task()
        self.assertEqual(self.chat_requests,[])
        await expect(self.page.get_by_role('textbox',name='工作消息',exact=True)).to_be_visible()
        await expect(self.page.get_by_role('button',name='添加智能体',exact=True)).to_have_count(0)


    def add_artifact_reply(self, run_id, artifacts, content='文件已生成'):
        run = {**self.run, 'id': run_id, 'text': content}
        self.task['messages'].append(self.message('assistant', {'client_request_id': run_id}, run))
        self.task['artifacts'].extend([{**item, 'run_id': run_id} for item in artifacts])

    async def test_inline_artifacts_stay_on_their_reply_after_reload_and_download_original(self):
        old = self.artifact('old', '报告.md', 1)
        old.update(mime='text/markdown', preview_file_id=None)
        new = {**old, 'id': 'new', 'file_id': 'file-new', 'version': 2}
        self.add_artifact_reply('run-1', [old], '[查看报告](outputs/%E6%8A%A5%E5%91%8A.md)')
        self.add_artifact_reply('run-2', [new], '已按要求修改')
        await self.open_task()
        for reload in [False, True]:
            if reload:
                await self.page.reload()
            replies = self.page.locator('.work-message.assistant')
            await expect(replies.nth(0).locator('[id="work-artifact-old"]')).to_have_count(1)
            await expect(replies.nth(1).locator('[id="work-artifact-new"]')).to_have_count(1)
            await expect(replies.nth(0).locator('[id="work-artifact-new"]')).to_have_count(0)
        await self.page.get_by_role('link').filter(has_text='查看报告').click()
        drawer = self.page.locator('.work-artifact-preview')
        await expect(drawer.get_by_text('报告内容', exact=False)).to_be_visible()
        async with self.page.expect_download() as info:
            await drawer.get_by_role('button', name='下载', exact=True).click()
        self.assertEqual((await info.value).suggested_filename, '报告.md')
        self.assertTrue(self.page.url.endswith('/work?taskId=task-1'))

    async def test_inline_image_preview_switches_images_and_fits_mobile(self):
        import base64
        png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a9X8AAAAASUVORK5CYII=')
        async def image(route):
            await route.fulfill(body=png, content_type='image/png')
        await self.page.route(self.origin + '/api/work/tasks/task-1/artifacts/*/preview', image)
        files = [{**self.artifact(str(i), f'图片{i}.png', 1), 'mime': 'image/png', 'preview_file_id': None} for i in [1, 2]]
        self.add_artifact_reply('work-run', files)
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        await self.open_task()
        first = self.page.locator('[id="work-artifact-1"]')
        await first.scroll_into_view_if_needed()
        await expect(first.get_by_role('img', name='图片1.png', exact=True)).to_be_visible()
        await first.get_by_role('button', name='预览 图片1.png', exact=True).click()
        drawer = self.page.locator('.work-artifact-preview')
        await expect(drawer.get_by_role('img', name='图片1.png', exact=True)).to_be_visible()
        await drawer.get_by_role('button', name='下一张图片', exact=True).click()
        await expect(drawer.get_by_role('img', name='图片2.png', exact=True)).to_be_visible()
        size = await self.page.evaluate('({width: innerWidth, scroll: document.documentElement.scrollWidth})')
        self.assertLessEqual(size['scroll'], size['width'] + 1)

    async def test_unpreviewable_document_still_opens_a_downloadable_file_panel(self):
        item = self.artifact('docx', '报告.docx', 1)
        item['preview_file_id'] = None
        self.add_artifact_reply('work-run', [item])
        await self.open_task()
        await self.page.get_by_role('button', name='预览 报告.docx', exact=True).click()
        drawer = self.page.locator('.work-artifact-preview')
        await expect(drawer.get_by_text('此格式暂不支持在线预览，可下载查看', exact=True)).to_be_visible()
        await expect(drawer.get_by_role('button', name='下载', exact=True)).to_be_enabled()

    async def test_new_task_discards_an_unfinished_artifact_preview(self):
        item = self.artifact('old', '报告.txt', 1)
        item.update(mime='text/plain', preview_file_id=None)
        self.add_artifact_reply('work-run', [item])
        entered, release = asyncio.Event(), asyncio.Event()
        async def delayed(route):
            entered.set()
            await release.wait()
            try:
                await route.fulfill(body='过期预览内容', content_type='text/plain')
            except Exception:
                pass  # Navigation cancels the old request.
        await self.page.route(self.origin + '/api/work/tasks/task-1/artifacts/old/preview', delayed)
        await self.open_task()
        await self.page.get_by_role('button', name='预览 报告.txt', exact=True).click()
        try:
            await asyncio.wait_for(entered.wait(), 3)
            await self.page.goto(self.origin + '/work')
        finally:
            release.set()
        await expect(self.page.get_by_role('textbox', name='工作目标', exact=True)).to_be_visible()
        await expect(self.page.get_by_text('过期预览内容', exact=True)).to_have_count(0)

    def artifact(self, identifier, name, version):
        return {'id':identifier,'run_id':'work-run','file_id':'file-'+identifier,'name':name,
                'logical_path':'outputs/'+name,'version':version,'size':16384,'mime':'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                'sha256':'a'*64,'validation':{'valid':True},'preview_file_id':'preview-'+identifier,
                'created_at':STAMP,'url':f'/api/work/tasks/task-1/artifacts/{identifier}/download',
                'preview_url':f'/api/work/tasks/task-1/artifacts/{identifier}/preview'}

    async def test_work_and_chat_share_the_same_composer_geometry_and_typography(self):
        async def surface():
            return await self.page.locator('.composer').evaluate('''node => {
                const surface = node.querySelector('.composer-surface');
                const input = node.querySelector('textarea');
                const button = node.querySelector('.composer-submit');
                const style = getComputedStyle(input);
                return { width: surface.getBoundingClientRect().width,
                    radius: getComputedStyle(surface).borderRadius,
                    font: style.fontFamily, size: style.fontSize, lineHeight: style.lineHeight,
                    buttonWidth: button.getBoundingClientRect().width,
                    buttonRadius: getComputedStyle(button).borderRadius };
            }''')
        await self.page.goto(self.origin + '/work')
        await expect(self.page.get_by_role('textbox', name='工作目标', exact=True)).to_be_visible()
        work_surface = await surface()
        await self.page.goto(self.origin + '/chat')
        await expect(self.page.get_by_role('textbox', name='消息内容', exact=True)).to_be_visible()
        self.assertEqual(work_surface, await surface())

    async def test_inline_model_change_preserves_draft_and_uses_task_version(self):
        self.options['models'].append({'id': 'model-2', 'name': '备用模型', 'max_output_tokens': 8192})
        await self.open_task()
        draft = self.page.get_by_role('textbox', name='工作消息', exact=True)
        await draft.fill('继续核对我的资料')
        await self.page.locator('.model-select').click()
        await self.page.get_by_text('备用模型', exact=True).click()
        await expect(self.page.locator('.model-select')).to_contain_text('备用模型')
        await expect(draft).to_have_value('继续核对我的资料')
        self.assertEqual(self.posts[-1], {'expected_version': 1, 'model_id': 'model-2'})
        self.assertEqual(self.runs, [])

    async def test_task_resource_editing_remains_available_without_execution_permission(self):
        self.options['models'].append({'id': 'model-2', 'name': '另一个工作模型', 'max_output_tokens': 8192})
        await self.page.route(self.origin + '/api/auth/me', lambda route: route.fulfill(json={
            'id': 'user-1', 'username': 'task-editor', 'is_admin': False,
            'permissions': granted_permissions('platform:work:read', 'platform:work:update')}))
        await self.open_task()
        await expect(self.page.get_by_role('textbox', name='工作消息', exact=True)).to_have_count(0)
        await self.task_action('选择模型')
        dialog = self.page.get_by_role('dialog', name='选择模型', exact=True)
        await expect(dialog).to_be_visible()
        await dialog.locator('.ant-select').click()
        await self.page.get_by_text('另一个工作模型', exact=True).click()
        await expect(dialog).to_be_hidden()
        self.assertEqual(self.posts[-1]['expected_version'], 1)
        self.assertEqual(self.posts[-1]['model_id'], 'model-2')
        self.assertEqual(self.runs, [])

    async def test_existing_artifacts_default_to_results_and_history_downloads_exact_version(self):
        self.task['artifacts']=[self.artifact('old','分析报告.docx',1),self.artifact('new','分析报告.docx',2)]
        seen=[]
        self.page.on('request',lambda request:seen.append(urlparse(request.url).path))
        await self.open_task()
        await self.page.get_by_role('button', name='查看资料与成果', exact=True).click()
        await expect(self.page.get_by_role('tab',name='成果 1',exact=True)).to_have_attribute('aria-selected','true')
        card=self.page.locator('.work-file')
        await expect(card).to_have_count(1)
        await expect(card).to_contain_text('v2')
        await card.get_by_role('button',name='查看文件版本',exact=True).click()
        async with self.page.expect_download() as saved:
            await self.page.get_by_role('menuitem',name=re.compile(r'^v1')).click()
        self.assertEqual((await saved.value).suggested_filename,'分析报告.docx')
        self.assertIn('/api/work/tasks/task-1/artifacts/old/download',seen)

    async def test_preview_is_safe_text_and_later_artifacts_preserve_manual_tab_choice(self):
        self.task['artifacts']=[self.artifact('new','分析报告.docx',2)]
        await self.open_task()
        await self.page.get_by_role('button', name='查看资料与成果', exact=True).click()
        await self.page.locator('.work-file').get_by_role('button',name='预览',exact=True).click()
        preview=self.page.locator('.work-artifact-preview')
        await expect(preview.locator('pre')).to_contain_text('<script>not executable</script>')
        await expect(preview.locator('script')).to_have_count(0)
        await preview.get_by_role('button',name='Close',exact=True).click()
        await self.page.get_by_role('tab',name='资料 0',exact=True).click()
        async def upload(route):
            self.task['artifacts'].append(self.artifact('later','分析报告.docx',3))
            await self.respond(route)
        await self.page.route(self.origin+'/api/work/tasks/task-1/files?*',upload)
        async with self.page.expect_file_chooser() as chooser:
            await self.page.get_by_role('button',name='上传任务资料',exact=True).click()
        await (await chooser.value).set_files({'name':'extra.txt','mimeType':'text/plain','buffer':b'x'})
        await expect(self.page.locator('.ant-drawer-open').get_by_text('extra.txt',exact=True)).to_be_visible()
        await expect(self.page.get_by_role('tab',name='资料 1',exact=True)).to_have_attribute('aria-selected','true')

    async def open_question(self, question):
        original = {'client_request_id': 'original-question', 'message': '分析销售数据'}
        prior = {**self.run, 'id': 'question-run', 'text': question['question']}
        self.task.update(execution_state='waiting_input', version=4, messages=[
            self.message('user', original), self.message('assistant', original, prior),
        ], steps=[{
            'id': 'question-step', 'run_id': prior['id'], 'action_id': 'question:question-run',
            'kind': 'question', 'name': 'ask_user', 'status': 'pending',
            'summary': '等候用户回复', 'result': None, 'created_at': STAMP, 'updated_at': STAMP,
            'details': {'question': question},
        }])
        await self.open_task()
        prompt = self.page.get_by_role('dialog', name='工作空间提问')
        await expect(prompt.get_by_text(question['question'], exact=True)).to_be_visible()
        return prompt

    async def test_ask_user_choice_survives_reload_and_accepts_notes(self):
        prompt = await self.open_question({'kind':'choice','question':'如何处理缺失日期？',
            'options':['仅比较完整日期','按原始数据计算'], 'recommended':'仅比较完整日期',
            'reason':'西南区缺少三天记录'})
        await expect(prompt.get_by_text('推荐')).to_be_visible()
        await expect(prompt.get_by_role('button',name='提交回复')).to_be_disabled()
        await prompt.get_by_role('button', name='稍后处理').click()
        await expect(prompt.get_by_text('查看待回复问题')).to_be_visible()
        await self.page.reload()
        await expect(prompt.get_by_text('西南区缺少三天记录')).to_be_visible()
        await prompt.get_by_role('button',name='仅比较完整日期').click()
        main = self.page.get_by_role('textbox', name='工作消息')
        field = prompt.get_by_role('textbox',name='其他方案或补充说明')
        await main.fill('注明口径')
        await expect(field).to_have_value('注明口径')
        await field.fill('注明口径和日期')
        await expect(main).to_have_value('注明口径和日期')
        await field.press('Escape')
        await expect(field).to_be_hidden()
        await expect(main).to_be_enabled()
        await prompt.get_by_role('button', name='查看待回复问题').click()
        await expect(field).to_have_value('注明口径和日期')
        await expect(prompt.get_by_role('button',name='仅比较完整日期')).to_have_attribute('aria-pressed','true')
        await prompt.get_by_role('button', name='提交回复').click()
        await expect(prompt).to_be_hidden()
        self.assertEqual(len(self.runs),1)
        self.assertTrue(self.runs[0]['resume'])
        self.assertNotIn('approval',self.runs[0])
        self.assertEqual(self.runs[0]['answer'],{'step_id':'question-step','choices':['仅比较完整日期'],'text':'注明口径和日期'})

    async def test_ask_user_plan_feedback_via_composer(self):
        prompt = await self.open_question({'kind':'plan','question':'是否按此计划执行？','steps':['核对','汇总']})
        await prompt.get_by_role('button',name='调整计划').click()
        composer = self.page.get_by_role('textbox', name='工作消息')
        feedback = prompt.get_by_role('textbox', name='计划修改意见')
        await expect(feedback).to_be_focused()
        await composer.fill('先检查缺失值')
        await expect(feedback).to_have_value('先检查缺失值')
        await expect(prompt.get_by_text('提交修改意见')).to_be_visible()
        await composer.press('Enter')
        await expect(prompt).to_be_hidden()
        self.assertEqual(self.runs[0]['answer'],{'step_id':'question-step','text':'先检查缺失值'})

    async def test_ask_user_accepts_multiple_options_and_custom_text(self):
        prompt = await self.open_question({'kind':'choice','question':'选择统计指标','multiple':True,'options':['销量','利润','客单价']})
        await prompt.get_by_role('button',name='销量').click()
        await prompt.get_by_role('button',name='利润').click()
        await prompt.get_by_role('textbox').fill('按季度汇总')
        await self.page.get_by_role('textbox', name='工作消息', exact=True).press('Enter')
        await expect(prompt).to_be_hidden()
        self.assertEqual(self.runs[0]['answer'],{'step_id':'question-step','choices':['销量','利润'],'text':'按季度汇总'})

    async def test_ask_user_plan_confirmation_is_not_permission(self):
        prompt = await self.open_question({'kind':'plan','question':'是否按此计划执行？','steps':['汇总','绘图']})
        await prompt.get_by_role('button',name='按计划继续').click()
        await expect(prompt).to_be_hidden()
        self.assertEqual(self.runs[0]['answer'],{'step_id':'question-step','confirm_plan':True})
        self.assertNotIn('approval',self.runs[0])

    async def test_ask_user_free_text_on_phone(self):
        await self.page.set_viewport_size({'width':390, 'height':844})
        prompt = await self.open_question({'kind':'input', 'question':'按哪个月份统计？'})
        await expect(prompt.get_by_role('button',name='提交回复')).to_be_disabled()
        composer = self.page.get_by_role('textbox',name='工作消息')
        field = prompt.get_by_role('textbox', name='补充信息')
        await expect(composer).to_be_visible()
        await expect(composer).to_be_enabled()
        await field.fill('十一月')
        await expect(composer).to_have_value('十一月')
        await field.dispatch_event('keydown',{'key':'Enter','code':'Enter','isComposing':True})
        await field.press('Shift+Enter')
        self.assertEqual(self.runs, [])
        self.assertFalse(await self.page.evaluate('document.documentElement.scrollWidth > window.innerWidth'))
        await field.press('Enter')
        await expect(prompt).to_be_hidden()
        await expect(composer).to_have_value('')
        self.assertEqual(len(self.runs),1)
        self.assertEqual(self.runs[0]['answer'],{'step_id':'question-step','text':'十一月'})

    async def test_question_conflict_keeps_choices_and_notes_on_same_step(self):
        prompt = await self.open_question({'kind': 'choice', 'question': '需要统计哪些指标？',
                                           'options': ['销量', '毛利'], 'multiple': True})
        attempts = []

        async def admission(route):
            attempts.append(route.request.post_data_json)
            if len(attempts) == 1:
                self.task.update(version=5, title='更新后的任务标题')
                return await route.fulfill(status=409, json={'error': {
                    'code': 'work_version_conflict', 'message': '任务已更新，请刷新后重试'}})
            await self.respond(route)

        await self.page.route('**/api/work/tasks/task-1/runs', admission)
        await prompt.get_by_role('button', name='销量').click()
        await prompt.get_by_role('textbox').fill('分区域统计')
        await prompt.get_by_role('button', name='提交回复').click()
        await expect(self.page.get_by_role('heading', name='更新后的任务标题')).to_be_visible()
        await expect(prompt.get_by_role('textbox')).to_have_value('分区域统计')
        await expect(prompt.get_by_role('button', name='销量')).to_have_attribute('aria-pressed', 'true')
        await prompt.get_by_role('button', name='提交回复').click()
        await expect(prompt).to_be_hidden()
        self.assertEqual(attempts[1]['answer'], attempts[0]['answer'])
        self.assertEqual(attempts[1]['expected_version'], 5)

    async def test_question_recheck_stale_step_unlocks_new_question(self):
        prompt = await self.open_question({'kind': 'input', 'question': '统计哪个月？'})
        attempts = []

        async def admission(route):
            attempts.append(route.request.post_data_json)
            if len(attempts) == 1:
                return await route.fulfill(status=503, json={'error': {
                    'code': 'unavailable', 'message': '结果尚未确认'}})
            self.task.update(version=6)
            self.task['steps'][0].update(id='new-step', details={'question': {
                'kind': 'input', 'question': '哪些区域需要单列？'}})
            await route.fulfill(status=409, json={'error': {
                'code': 'work_approval_stale', 'message': '问题已处理，请刷新任务'}})

        await self.page.route('**/api/work/tasks/task-1/runs', admission)
        await prompt.get_by_role('textbox').fill('五月')
        await prompt.get_by_role('button', name='提交回复').click()
        await self.page.get_by_role('button', name='确认原请求').click()
        await expect(prompt.get_by_text('哪些区域需要单列？')).to_be_visible()
        await expect(prompt.get_by_role('textbox')).to_be_enabled()
        await expect(prompt.get_by_role('textbox')).to_have_value('')
        await expect(self.page.get_by_role('button', name='确认原请求')).to_have_count(0)
        self.assertEqual(attempts, [attempts[0], attempts[0]])

    async def test_question_double_submit_and_retry_after_rejection(self):
        prompt = await self.open_question({'kind':'input','question':'使用哪个城市？'})
        attempts = []
        started, release = asyncio.Event(), asyncio.Event()

        async def admission(route):
            attempts.append(route.request.post_data_json)
            if len(attempts) == 1:
                started.set()
                await release.wait()
                return await route.fulfill(status=422, json={'error': {
                    'code': 'work_answer_invalid', 'message': '请核对回复'}})
            await self.respond(route)

        await self.page.route('**/api/work/tasks/task-1/runs', admission)
        main = self.page.get_by_role('textbox', name='工作消息', exact=True)
        field = prompt.get_by_role('textbox')
        await field.fill('贵阳')
        try:
            await field.press('Enter')
            await asyncio.wait_for(started.wait(), 4)
            await main.dispatch_event('keydown', {'key':'Enter','code':'Enter'})
            await prompt.get_by_role('button', name='提交回复').dispatch_event('click')
            await expect(main).to_be_disabled()
            self.assertEqual(len(attempts), 1)
        finally:
            release.set()
        await expect(main).to_be_enabled()
        await expect(field).to_have_value('贵阳')
        await main.fill('贵阳市')
        await prompt.get_by_role('button', name='提交回复').click()
        await expect(prompt).to_be_hidden()
        self.assertEqual(len(attempts), 2)
        self.assertNotEqual(attempts[0]['client_request_id'],attempts[1]['client_request_id'])
        self.assertEqual(attempts[1]['answer']['text'], '贵阳市')

    async def test_new_message_does_not_inherit_last_execution_while_admitting(self):
        body = {'client_request_id': 'previous', 'message': '查询本周天气'}
        self.task.update(execution_state='completed',messages=[
            self.message('user', body),self.message('assistant',body,{**self.run,'id':'previous-run'})],
            steps=[{'id':'prior','run_id':'previous-run','action_id':'prior',
                'kind':'tool','name':'web_search','status':'completed','summary':'查询本周天气',
                'details':{},'result':None,'created_at':STAMP,'updated_at':STAMP}])
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed(route):
            started.set()
            await release.wait()
            await self.respond(route)

        await self.page.route('**/api/work/tasks/task-1/runs',delayed)
        await self.open_task()
        await expect(self.page.locator('.work-progress__toggle')).to_have_count(1)
        main=self.page.get_by_role('textbox',name='工作消息', exact=True)
        try:
            await main.fill('计算 8 加 9')
            await main.press('Enter')
            await asyncio.wait_for(started.wait(), 4)
            latest = self.page.locator('.work-message.assistant').last
            self.assertEqual(await latest.locator('.work-progress__count').count(), 0)
        finally:
            release.set()
        await expect(main).to_be_enabled()

    async def test_approval_card_persists_after_dismissal_and_refresh(self):
        action = 'a' * 64
        original = {'client_request_id': 'original-approval', 'message': '运行测试脚本'}
        prior = {**self.run, 'id': 'approval-run', 'text': ''}
        self.task['messages'] = [
            self.message('user', original),
            self.message('assistant', original, prior),
        ]
        self.task.update(execution_state='waiting_approval', version=4)
        self.task['steps'] = [{
            'id': 'approval-step', 'run_id': prior['id'], 'action_id': 'approval:approval-run',
            'kind': 'approval', 'name': 'tool_approval', 'status': 'pending',
            'summary': '等待确认操作', 'result': None, 'created_at': STAMP, 'updated_at': STAMP,
            'details': {'actions': {action: {'name': 'run_python', 'arguments': {'code': 'print(42)'}}}},
        }]
        await self.open_task()
        dialog = self.page.get_by_role('region', name='需要操作沙盒')
        await expect(dialog).to_be_visible()
        await expect(dialog.get_by_text('print(42)', exact=False)).to_have_count(0)
        await dialog.get_by_role('button', name='查看详情').click()
        await expect(dialog.get_by_text('print(42)', exact=False)).to_be_visible()
        await dialog.get_by_role('button', name='稍后处理').click()
        await expect(dialog.get_by_role('button', name='允许本轮')).to_have_count(0)
        await expect(self.page.get_by_role('textbox', name='工作消息')).to_be_disabled()
        await self.page.get_by_role('button', name='查看待确认操作').click()
        await expect(dialog).to_be_visible()
        await self.page.reload()
        await expect(dialog).to_be_visible()
        await dialog.get_by_role('button', name='拒绝本轮', exact=True).click()
        await expect(dialog).to_be_hidden()
        await expect(self.page.get_by_text('核实后的结论', exact=True)).to_be_visible()
        self.assertEqual(self.runs[0]['approval'], {
            'step_id': 'approval-step', 'scope': 'sandbox_turn', 'decisions': {action: 'reject'},
        })
        self.assertTrue(self.runs[0]['resume'])
        self.assertEqual(self.runs[0]['expected_version'], 4)
        self.assertEqual(sum(message['role'] == 'user' for message in self.task['messages']), 1)

    async def test_failed_task_continue_uses_checkpoint_without_resending_goal(self):
        original = {'client_request_id': 'original-request', 'message': '只制作一次报告'}
        self.task['goal'] = original['message']
        self.task['messages'].append(self.message('user', original))
        failed = {**self.run, 'id': 'failed-run', 'status': 'failed', 'text': '',
                  'error': {'code': 'work_model_failed', 'message': '最终答复失败，成果已保留'}}
        self.task['messages'].append(self.message('assistant', original, failed))
        self.task.update(execution_state='failed', version=4)
        await self.open_task()
        await expect(self.page.get_by_role('button', name='重新执行', exact=True)).to_have_count(0)
        await self.page.get_by_role('button', name='继续执行', exact=True).click()
        await expect(self.page.get_by_text('核实后的结论', exact=True)).to_be_visible()
        self.assertEqual(len(self.runs), 1)
        self.assertTrue(self.runs[0]['resume'])
        self.assertEqual(self.runs[0]['message'], '')
        self.assertNotEqual(self.runs[0]['client_request_id'], original['client_request_id'])
        self.assertEqual([item['content'] for item in self.task['messages'] if item['role'] == 'user'], [original['message']])

    async def test_pause_summary_has_reason_progress_latest_valid_file_and_resume(self):
        self.run.update(status='interrupted', text='', error={
            'code':'work_budget_exhausted', 'message':'本轮模型调用预算已用完，可以继续任务'})
        self.task.update(execution_state='paused',
                         plan=[{'content':f'核对台账{n}', 'status':'completed' if n<=3 else 'pending'}
                               for n in range(1,6)])
        body={'client_request_id':'paused-original','message':'核对 5 份台账'}
        self.task['messages']=[self.message('user',body),self.message('assistant',body,self.run)]
        self.task['artifacts']=[self.artifact('summary','汇总表.csv',2),self.artifact('old','汇总表.csv',1),
                                {**self.artifact('invalid','损坏文件.csv',1),'validation':{'valid':False}},
                                {**self.artifact('unrelated','另一轮文件.csv',1),'run_id':'previous'}]
        await self.open_task()
        card = self.page.get_by_role('region',name='任务暂停摘要')
        await expect(card.get_by_text('已完成 3 项，剩余 2 项')).to_be_visible()
        await expect(card.get_by_text('核对台账4', exact=True)).to_be_visible()
        await expect(self.page.get_by_text('本轮模型调用预算已用完，可以继续任务',exact=True)).to_have_count(1)
        await expect(card.get_by_role('button',name='汇总表.csv')).to_have_count(1)
        await expect(card.get_by_text('损坏文件.csv')).to_have_count(0)
        await expect(card.get_by_text('另一轮文件.csv')).to_have_count(0)
        await self.page.reload()
        await self.page.set_viewport_size({'width':390,'height':844})
        await expect(card).to_be_visible()
        await card.get_by_role('button', name='汇总表.csv').click()
        preview = self.page.locator('.work-artifact-preview')
        await expect(preview).to_be_visible()
        async with self.page.expect_download() as pending:
            await preview.get_by_role('button',name='下载',exact=True).click()
        self.assertEqual((await pending.value).suggested_filename,'汇总表.csv')
        await self.page.keyboard.press('Escape')
        await expect(preview).to_be_hidden()
        self.run.update(status='completed',error=None,text='已核对 5 份台账')
        await card.get_by_role('button', name='继续执行').click()
        await expect(card).to_be_hidden()
        self.assertEqual(len(self.runs),1)
        self.assertTrue(self.runs[0]['resume'])
        self.assertEqual(self.runs[0]['message'],'')

    async def test_budget_partial_without_plan_survives_refresh_and_resumes_once(self):
        self.run.update(status='completed', text='时间已确认，台账待核对。')
        body = {'client_request_id': 'partial', 'message': '查时间并核对台账'}
        self.task.update(execution_state='paused', plan=[], steps=[{
            'id': 'step-close', 'run_id': self.run['id'], 'action_id': 'closing',
            'kind': 'model', 'name': 'agent', 'status': 'succeeded', 'summary': '模型调用完成',
            'details': {}, 'result': {'closing_reason': 'batch', 'delivery': 'partial'},
            'created_at': STAMP, 'updated_at': STAMP,
        }])
        self.task['messages'] = [self.message('user', body), self.message('assistant', body, self.run)]
        await self.open_task()
        await self.page.reload()
        card = self.page.get_by_role('region', name='任务暂停摘要')
        await expect(card.get_by_text('剩余工具次数不足，部分操作尚未执行。')).to_be_visible()
        await expect(self.page.get_by_text(self.run['text'], exact=True)).to_be_visible()
        self.run.update(text='台账核对完成。')
        await card.get_by_role('button', name='继续执行').click()
        await expect(card).to_be_hidden()
        self.assertEqual(len(self.runs), 1)
        self.assertTrue(self.runs[0]['resume'])
        self.assertEqual(self.runs[0]['message'], '')

    async def test_insufficient_credits_pause_survives_refresh_and_continues_original_goal(self):
        self.run.update(status='interrupted', text='', error={
            'code': 'credits_insufficient', 'message': '可用积分不足'})
        body = {'client_request_id': 'credit-pause', 'message': '核对台账'}
        self.task.update(execution_state='paused', messages=[
            self.message('user', body), self.message('assistant', body, self.run)])
        await self.open_task()
        await self.page.reload()
        card = self.page.get_by_role('region', name='任务暂停摘要')
        await expect(card.get_by_text('可用积分不足', exact=True)).to_be_visible()
        await expect(card.get_by_text('请联系管理员补充积分，再点击“继续执行”。')).to_be_visible()
        self.run.update(status='completed', text='台账已核对。', error=None)
        await card.get_by_role('button', name='继续执行').click()
        await expect(card).to_be_hidden()
        await expect(self.page.get_by_text('台账已核对。', exact=True)).to_be_visible()
        self.assertEqual(len(self.runs), 1)
        self.assertTrue(self.runs[0]['resume'])
        self.assertEqual(self.runs[0]['message'], '')

    async def test_budget_pause_has_accessible_continue_without_duplicate_user_question(self):
        self.run.update(status='interrupted',error={'code':'work_budget_exhausted','message':'本轮预算已用完'})
        body={'client_request_id':'original','message':'完成原始目标'}
        self.task['messages']=[self.message('user',body),self.message('assistant',body,self.run)]
        self.task['execution_state']='paused'
        await self.open_task()
        self.run.update(status='completed',error=None)
        button=self.page.get_by_role('button',name='继续执行',exact=True)
        await expect(button).to_be_enabled()
        await button.click()
        await expect(self.page.get_by_text('核实后的结论',exact=True).last).to_be_visible()
        self.assertTrue(self.runs[0]['resume'])
        self.assertEqual(self.runs[0]['message'],'')
        self.assertEqual(sum(message['role']=='user' for message in self.task['messages']),1)

    async def test_legacy_history_keeps_participant_names_without_member_commands(self):
        self.task.update(mode='legacy',model_id=None,configuration=None,members=[{'agent_id':'old-agent','agent_name_snapshot':'历史研究助手','agent_revision':1,'latest_agent_revision':None,'available':False,'removed_at':STAMP}])
        await self.open_task()
        await self.task_action('查看完整目标')
        info=self.page.get_by_role('dialog',name='工作目标',exact=True)
        await expect(info.get_by_text('历史研究助手',exact=True)).to_be_visible()
        await expect(self.page.get_by_role('button',name='采用最新配置',exact=True)).to_have_count(0)


if __name__=='__main__':
    unittest.main(verbosity=2)
