"""Task-scoped tools over public file services and the reusable sandbox adapter."""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import timedelta
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, cast
from uuid import UUID

from packaging.requirements import InvalidRequirement, Requirement

from daip.application.execution.sandbox_slots import reserve_sandbox_slot
from daip.application.work.document_budget import tool_result_tokens
from daip.application.work.search_policy import SearchPolicy
from daip.application.work.snapshots import skill_selection
from daip.infrastructure.sandbox import SandboxFile, SandboxInput, SandboxSession, sandbox_path
from daip.modules.files.public import FileInfo
from daip.modules.models.public import ModelToolCall
from daip.modules.search.public import WebSearchRequest
from daip.modules.skills.public import ParsedSkillPackage, SkillRevisionValue
from daip.modules.work.public import (
    WORK_CODE_TOOLS,
    WORK_CODE_TOOLSETS,
    WORK_SANDBOX_APPROVAL_TOOLS,
    WORK_TOOLSETS,
    AgentTaskConfiguration,
    ApprovalDecision,
    StepStatus,
    TaskDetail,
    WorkArtifactInfo,
    WorkPlanItem,
    WorkSandboxInfo,
    WorkScheduleConfig,
    WorkScheduleDraft,
    normalize_work_fact,
)
from daip.runtime.contracts import ClaimedRun
from daip.shared.errors import AppError
from daip.shared.platform_permissions import has_capability
from daip.shared.principal import Principal
from daip.shared.time import platform_time, utcnow

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from daip.application.work.agent import WorkAgentService
    from daip.application.work.execution import ExecutionProgress
    from daip.infrastructure.sandbox import SandboxCommandResult

CODE_TOOLS = WORK_CODE_TOOLS
MAX_SNAPSHOT_BYTES = 100 * 1024 * 1024
MAX_TOOL_PREVIEW = 10000
MAX_SKILL_REQUIREMENTS_BYTES = 2048
MAX_SKILL_REQUIREMENTS = 20
MAX_SKILL_TEXT_BYTES = 65536
MIN_DOCUMENT_RESULT_TOKENS = 512
READ_TOOLS = frozenset({'read_document', 'read_sheet', 'inspect_file'})
MIN_PARALLEL_READS = 2
MAX_PARALLEL_READS = 3
MAX_DEPENDENCY_ERROR = 600
EMPTY_SHA256 = hashlib.sha256(b'').hexdigest()


class _CommandSnapshotError(AppError):
    def __init__(self, error: AppError, outcome: 'SandboxCommandResult') -> None:
        super().__init__(error.code, error.message, error.status_code, details=error.details)
        self.outcome = outcome


class WorkspaceTools:
    def __init__(
        self,
        service: 'WorkAgentService',
        claim: ClaimedRun,
        principal: Principal,
        progress: 'ExecutionProgress',
        project: Callable[[ClaimedRun, 'ExecutionProgress'], Awaitable[None]],
    ) -> None:
        self.service, self.context, self.claim = service, service.context, claim
        self.principal, self.progress, self.project = principal, progress, project
        self.session: SandboxSession | None = None
        self.lease_id: UUID | None = None
        self._failed_operations: set[str] = set()
        files = claim.payload.get('workspace_files', [])
        self.workspace_files = (
            [dict(item) for item in files if isinstance(item, dict)] if isinstance(files, list) else []
        )
        self.staged: dict[str, SandboxInput] = {}
        self._skill_packages: dict[str, ParsedSkillPackage] = {}
        self._workspace_sequence = 0
        self._workspace_loaded = False
        self._workspace_run_id: UUID | None = None
        self._mutation_pending = False
        self._lock = asyncio.Lock()
        self._read_slots = asyncio.Semaphore(MAX_PARALLEL_READS)
        self._stage_lock = asyncio.Lock()
        self._published: tuple[str, ...] | None = None
        self._read_share: int | None = None
        self.approval_tools: frozenset[str] = frozenset()
        self.approval_decisions: dict[str, ApprovalDecision] = {}
        self.sandbox_decision: ApprovalDecision | None = None
        self.search_policy = SearchPolicy(getattr(self.context.policy, 'web_search_calls', 6))

    @property
    def blocking(self) -> bool:
        return bool(self._failed_operations)

    def _failure(self, operation: str, *, failed: bool) -> None:
        if failed:
            self._failed_operations.add(operation)
        else:
            self._failed_operations.discard(operation)

    async def _restore_workspace(self) -> None:
        if self._workspace_loaded:
            return
        async with self.context.database.sessions() as session:
            latest = await self.context.tasks.latest_workspace_files(session, self.claim.resource_id)
        if latest is not None:
            self._workspace_run_id = latest.run_id
            self._workspace_sequence, self.workspace_files = latest.sequence, latest.files
            if self.claim.payload.get('resume') is True or latest.run_id == self.claim.id:
                self._failed_operations = set(latest.failed_operations)
        self._workspace_loaded = True

    async def _detail(self) -> TaskDetail:
        async with self.context.database.sessions() as session:
            return await self.context.tasks.detail(session, self.principal, self.claim.resource_id)

    async def _file(self, identifier: str) -> tuple[FileInfo, bytes, str]:
        try:
            file_id = UUID(identifier)
        except ValueError:
            raise AppError('invalid_file_id', '请使用当前任务中的文件编号', 422) from None
        detail = await self._detail()
        item = next((item for item in detail.inputs if item.file_id == file_id), None)
        artifact = next((item for item in detail.artifacts if file_id in (item.id, item.file_id)), None)
        if item is None and artifact is None:
            async with self.context.database.sessions() as session:
                artifact = await self.context.tasks.artifact(session, self.principal, self.claim.resource_id, file_id)
        native_id = item.file_id if item is not None else artifact.file_id if artifact is not None else file_id
        info, content = await self.context.queries.read(self.principal.personal(), native_id)
        path = f'inputs/{file_id.hex}/{info.original_filename}'
        staged = SandboxInput(path, content)
        async with self._stage_lock:
            if path not in self.staged:
                if self.session is not None:
                    await self.session.add_input(staged)
                self.staged[path] = staged
        return info, content, path

    async def _sandbox(self) -> SandboxSession:
        if self.session is not None:
            return self.session
        await self.service.guard(self.claim, code=True)
        self.progress.code_execution_started = True
        await self._restore_workspace()
        if not await self.context.sandbox.check():
            raise AppError('work_sandbox_unavailable', '文件处理环境暂时不可用，已有资料和成果保留', 503)
        detail = await self._detail()
        for task_input in detail.inputs:
            await self._file(str(task_input.file_id))
        # Restore selected packages on every fresh sandbox, including checkpoint
        # continuation where load_skill is already recorded and will not run again.
        for skill in skill_selection(self.claim.payload).revisions:
            package = await self._skill_package(skill)
            for path, content in package.files:
                item = SandboxInput(f'{self._skill_root(skill)}/{path}', content)
                self.staged[item.path] = item
        initial = []
        for snapshot in self.workspace_files:
            if snapshot.get('empty') is True:
                if snapshot.get('sha256') != EMPTY_SHA256:
                    raise AppError('file_integrity_error', '工作现场快照校验失败', 503)
                initial.append(SandboxInput(str(snapshot['path']), b''))
                continue
            file_id = UUID(str(snapshot['file_id']))
            info, content = await self.context.queries.read(self.principal.personal(), file_id)
            if info.sha256 != snapshot['sha256']:
                raise AppError('file_integrity_error', '工作现场快照校验失败', 503)
            initial.append(SandboxInput(str(snapshot['path']), content))
        try:
            lease = await self._reserve_sandbox()
            self.lease_id = lease.id
            created = await self.context.sandbox.create(
                self.claim.id, self.claim.attempt_id, inputs=tuple(self.staged.values()), initial_files=tuple(initial)
            )
            self.session = created
            try:
                async with self.context.database.sessions.begin() as session:
                    await self.context.tasks.bind_sandbox(session, lease.id, self.claim.attempt_id, created.id)
            except BaseException:
                await self.close()
                raise
        finally:
            waited = self.progress.waiting_sandbox
            self.progress.waiting_sandbox = False
        if waited:
            await self.project(self.claim, self.progress)
        return created

    async def _reserve_sandbox(self) -> WorkSandboxInfo:
        async def waiting() -> None:
            self.progress.waiting_sandbox = True
            await self.project(self.claim, self.progress)

        policy = self.context.policy
        return await reserve_sandbox_slot(
            self.context.database,
            self.context.runs,
            self.context.tasks,
            self.claim,
            task_id=self.claim.resource_id,
            limit=policy.sandbox_max_concurrent,
            image=policy.sandbox_image,
            lifetime=policy.run_seconds,
            deadline=self.progress.deadline or utcnow() + timedelta(seconds=policy.run_seconds),
            on_wait=waiting,
        )

    async def _register(self, path: str, content: bytes, purpose: str, *, parent: UUID | None = None) -> FileInfo:
        key = await self.context.files.storage.put(content)
        async with self.context.objects.registration(key) as session:
            await self.context.runs.lock_execution(session, self.claim.id, self.claim.attempt_id, allow_cancel=False)
            return await self._create_file(session, path, content, key, purpose, parent=parent)

    async def _create_file(
        self,
        session: 'AsyncSession',
        path: str,
        content: bytes,
        key: str,
        purpose: str,
        *,
        parent: UUID | None = None,
    ) -> FileInfo:
        info = await self.context.files.create(
            session,
            self.principal.personal(),
            filename=PurePosixPath(path).name,
            content=content,
            storage_key=key,
            source_file_id=parent,
            purpose=purpose,
        )
        if parent is None:
            await self.service.bind_file(session, self.principal, self.claim.resource_id, info)
        else:
            snapshot = await self.context.files.source_snapshot(
                session, self.principal.personal(), parent, artifact_file_id=info.id
            )
            await self.context.files.references.bind_sources(
                session,
                self.principal.personal(),
                (snapshot,),
                resource_type='work_agent_task',
                resource_id=self.claim.resource_id,
            )
        return info

    async def _store_artifact(self, item: SandboxFile) -> WorkArtifactInfo:
        preview = next(
            (value for value in item.previews if value.content and value.path.lower().endswith(('.pdf', '.png'))), None
        )
        keys = []
        try:
            keys.append(await self.context.files.storage.put(item.content))
            if preview is not None:
                keys.append(await self.context.files.storage.put(preview.content))
        except BaseException:
            for key in keys:
                await self.context.objects.discard_unregistered(key)
            raise
        async with self.context.objects.registrations(tuple(keys)) as session:
            await self.context.runs.lock_execution(session, self.claim.id, self.claim.attempt_id, allow_cancel=False)
            info = await self._create_file(session, item.path, item.content, keys[0], 'work_artifact')
            preview_id = None
            if preview is not None:
                preview_info = await self._create_file(
                    session, preview.path, preview.content, keys[1], 'work_preview', parent=info.id
                )
                preview_id = preview_info.id
            return await self.context.tasks.record_artifact(
                session,
                self.claim.resource_id,
                self.claim.id,
                self.claim.attempt_id,
                file=info,
                logical_path=item.path,
                validation=item.validation,
                preview_file_id=preview_id,
            )

    async def _snapshot(self) -> None:
        if self.session is None:
            return
        values = await self.session.snapshot_files()
        if sum(len(item.content) for item in values) > MAX_SNAPSHOT_BYTES:
            raise AppError('work_snapshot_too_large', '工作现场超过100MiB，请清理中间文件后继续', 422)
        previous = {str(item['path']): item for item in self.workspace_files}
        records = []
        for item in values:
            sandbox_path(item.path, roots=('working', 'outputs'))
            sha = hashlib.sha256(item.content).hexdigest()
            old = previous.get(item.path)
            if old is not None and old['sha256'] == sha:
                records.append(old)
                continue
            if not item.content:
                records.append({'path': item.path, 'empty': True, 'sha256': sha})
                continue
            info = await self._register(item.path, item.content, 'work_checkpoint')
            records.append({'path': item.path, 'file_id': str(info.id), 'sha256': info.sha256})
        self.workspace_files = records
        self._published = None

    async def _publish(self, *, required: bool = True) -> dict[str, object]:
        sandbox = await self._sandbox()
        files = await sandbox.collect_outputs()
        if not files and not required:
            return {'success': True, 'data': {'artifacts': []}, 'error': None}
        existing = (await self._detail()).artifacts
        published: list[WorkArtifactInfo] = []
        rejected = []
        for item in files:
            sandbox_path(item.path, roots=('outputs',))
            if not item.content:
                rejected.append(
                    {'path': item.path, 'code': 'work_artifact_empty', 'message': '成果文件为空，请补充内容后重新发布'}
                )
                continue
            prior = next((old for old in existing if old.logical_path == item.path), None)
            if prior is not None and prior.sha256 == item.sha256 and prior.size == len(item.content):
                await self.context.queries.read(self.principal.personal(), prior.file_id)
                published.append(prior)
                continue
            self._mutation_pending = True
            published.append(await self._store_artifact(item))
        valid = not rejected and all(item.validation.get('valid') is True for item in published)
        self._failure('publication', failed=not valid or not published)
        self._published = tuple(item.name for item in published if item.validation.get('valid') is True)
        return {
            'success': valid and bool(published),
            'data': {'artifacts': [item.model_dump(mode='json') for item in published], 'rejected': rejected},
            'error': None
            if valid and published
            else {'code': 'work_artifact_invalid', 'message': '没有可交付成果或有文件未通过检查，请修正后重新发布'},
        }

    def prepare_reads(self, calls: tuple[ModelToolCall, ...]) -> None:
        # LangGraph finishes the entire tool batch before invoking the next model.
        # Keep mixed batches, aliases of the same file and dependent pages serialized.
        self._read_share = None
        if len(calls) < MIN_PARALLEL_READS or any(call.name not in READ_TOOLS for call in calls):
            return
        try:
            ids = {UUID(str(json.loads(call.arguments)['file_id'])) for call in calls}
        except (ValueError, TypeError, KeyError):
            return
        if (
            len(ids) != len(calls)
            or len({call.id for call in calls}) != len(calls)
            or len(calls) > self.context.policy.tool_calls - self.progress.tool_calls
        ):
            return
        share = self.progress.tool_result_tokens // len(calls)
        if share >= MIN_DOCUMENT_RESULT_TOKENS:
            self._read_share = share

    async def invoke(self, name: str, arguments: dict[str, object], action_id: str) -> dict[str, object]:
        if self._read_share is not None and name in READ_TOOLS:
            async with self._read_slots:
                async with self._lock:
                    early = await self._prepare(name, arguments, action_id)
                if early is not None:
                    return early
                return await self._invoke(name, arguments, action_id)
        async with self._lock:
            early = await self._prepare(name, arguments, action_id)
            if early is not None:
                return early
            return await self._invoke(name, arguments, action_id)

    def _approval_decision(self, name: str, action_id: str) -> ApprovalDecision | None:
        if action_id in self.approval_decisions:
            return self.approval_decisions[action_id]
        if name in WORK_SANDBOX_APPROVAL_TOOLS or (self.sandbox_decision == 'reject' and name in CODE_TOOLS):
            return self.sandbox_decision
        return None

    async def _prepare(self, name: str, arguments: dict[str, object], action_id: str) -> dict[str, object] | None:
        groups = arguments.get('groups')
        code = name in CODE_TOOLS or (
            name in {'load_tools', 'load_skill'}
            and isinstance(groups, list)
            and any(isinstance(group, str) and group in WORK_CODE_TOOLSETS for group in groups)
        )
        decision = self._approval_decision(name, action_id)
        self.principal = await self.service.guard(self.claim, code=code and decision != 'reject')
        await self._restore_workspace()
        cached = await self._cached_result(name, arguments, action_id)
        if cached is not None:
            if name == 'web_search':
                self.search_policy.cached(cached)
            return self._shown(name, cached, action_id)
        if name in self.approval_tools and decision is None:
            raise AppError('work_approval_required', '此工具调用需要先确认，操作未执行', 409)
        if self.progress.tool_calls >= self.context.policy.tool_calls:
            raise AppError('work_budget_exhausted', '本轮工具调用预算已用完，可以继续任务', 409)
        self.progress.tool_calls += 1
        if decision == 'reject':
            result: dict[str, object] = {
                'success': False,
                'error': {'code': 'work_approval_rejected', 'message': '用户已拒绝本次操作，操作未执行'},
            }
            await self._record(
                name,
                arguments,
                action_id,
                status='failed',
                summary='用户拒绝，操作未执行',
                result=self._confirmed_result(result),
            )
            return self._shown(name, result, action_id)
        await self._record(name, arguments, action_id, status='running')
        await self.project(self.claim, self.progress)
        self._mutation_pending = False
        return None

    async def _invoke(self, name: str, arguments: dict[str, object], action_id: str) -> dict[str, object]:
        try:
            raw = await self._dispatch(name, arguments)
            result = normalize_work_fact(raw)
            if json.dumps(result, ensure_ascii=True) != json.dumps(raw, ensure_ascii=True):
                result['text_escaping'] = '工具文本中的控制字符以 Unicode 转义显示，文件内容保持原样'
            success = result.get('success') is not False
            await self._record(
                name,
                arguments,
                action_id,
                status='succeeded' if success else 'failed',
                result=self._confirmed_result(result),
            )
            self._mutation_pending = False
            await self.project(self.claim, self.progress)
            return self._shown(name, result, action_id)
        except AppError as error:
            uncertain = (
                self._mutation_pending
                or error.code
                in {
                    'sandbox_execution_uncertain',
                    'work_execution_uncertain',
                    'work_step_uncertain',
                }
                or (name == 'web_search' and 'uncertain' in error.code)
            )
            if name in {'run_python', 'execute', 'write_file', 'publish_outputs'}:
                operation = (
                    'execution'
                    if name in {'run_python', 'execute'}
                    else 'publication'
                    if name == 'publish_outputs'
                    else 'write_file'
                )
                self._failure(operation, failed=True)
            failure: dict[str, object] = {'success': False, 'error': {'code': error.code, 'message': error.message}}
            if isinstance(error, _CommandSnapshotError):
                failure['data'] = asdict(error.outcome)
                failure['snapshot'] = {'status': 'failed'}
            if name == 'web_search':
                failure['search_policy'] = self.search_policy.metadata()
            await self._record(
                name,
                arguments,
                action_id,
                status='unknown' if uncertain else 'failed',
                summary=error.message[:2000],
                result=failure if uncertain else self._confirmed_result(failure),
            )
            if uncertain:
                raise AppError(
                    'work_execution_uncertain',
                    '联网搜索结果尚未确认，原请求记录已保留，请稍后补充新的查询要求'
                    if name == 'web_search'
                    else '文件操作结果尚未完整确认，请检查执行记录和成果后继续',
                    409,
                ) from error
            if error.code == 'sandbox_dependency_failed' or name == 'web_search':
                return self._shown(name, failure, action_id)
            self.progress.tool_result_tokens = max(
                0, self.progress.tool_result_tokens - tool_result_tokens({**failure, 'data': None})
            )
            raise

    async def _cached_result(
        self,
        name: str,
        arguments: dict[str, object],
        action_id: str,
    ) -> dict[str, object] | None:
        async with self.context.database.sessions() as session:
            cached = await self.context.tasks.cached_step(session, self.claim.resource_id, action_id)
        if cached is None:
            return None
        if cached.kind != 'tool' or cached.name != name or cached.details != self._tool_details(arguments):
            raise AppError('idempotency_conflict', '执行编号已用于其他工具或不同参数', 409)
        if cached.status in {'succeeded', 'completed', 'failed'} and cached.result is not None:
            data = cached.result.get('data')
            if name == 'write_todos' and isinstance(data, dict) and isinstance(data.get('todos'), list):
                self.progress.plan = tuple(
                    WorkPlanItem.model_validate(item).model_dump(mode='json') for item in data['todos']
                )
            return {key: value for key, value in cached.result.items() if not key.startswith('_workspace_')}
        if cached.status in {'running', 'unknown', 'cancelled', 'succeeded', 'completed', 'failed'}:
            raise AppError('work_execution_uncertain', '上次操作结果尚未确认，请检查成果后补充新的处理要求', 409)
        return None

    def _confirmed_result(self, result: dict[str, object]) -> dict[str, object]:
        self._workspace_sequence += 1
        return {
            **result,
            '_workspace_files': self.workspace_files,
            '_workspace_sequence': self._workspace_sequence,
            '_workspace_failures': sorted(self._failed_operations),
        }

    async def _record(
        self,
        name: str,
        arguments: dict[str, object],
        action_id: str,
        *,
        status: StepStatus,
        summary: str | None = None,
        result: dict[str, object] | None = None,
    ) -> None:
        async with self.context.database.sessions.begin() as session:
            await self.context.tasks.record_step(
                session,
                self.claim.resource_id,
                self.claim.id,
                self.claim.attempt_id,
                action_id=action_id,
                kind='tool',
                name=name,
                status=status,
                summary=str(
                    normalize_work_fact({'text': summary if summary is not None else self._label(name)})['text']
                ),
                details=self._tool_details(arguments),
                result=normalize_work_fact(result) if result is not None else None,
            )

    @staticmethod
    def _tool_details(arguments: dict[str, object]) -> dict[str, object]:
        normalized = normalize_work_fact(arguments)
        try:
            encoded = json.dumps(arguments, sort_keys=True, ensure_ascii=True, allow_nan=False).encode('ascii')
        except (TypeError, ValueError):
            raise AppError('invalid_work_fact', '工具参数必须是有效 JSON', 422) from None
        return {'arguments': normalized, 'arguments_fingerprint': hashlib.sha256(encoded).hexdigest()}

    @staticmethod
    def _present(result: dict[str, object], action_id: str, *, document: bool = False) -> dict[str, object]:
        # Audit facts keep full runtime metadata; the model needs business output first.
        data = result.get('data')
        if document and isinstance(data, dict) and data.get('read_mode') == 'budgeted':
            return result
        if isinstance(data, dict) and 'exit_code' in data and 'environment' in data:
            environment = data['environment']
            shown = {key: value for key, value in data.items() if key != 'environment'}
            if environment:
                shown['full_message_id'] = action_id
            result = {**result, 'data': shown}
        error = result.get('error')
        if isinstance(error, dict) and error.get('code') == 'sandbox_dependency_failed':
            message = str(error.get('message', '依赖准备失败'))
            if any(value in message.lower() for value in ('timed out', 'timeouterror', 'readtimeout')):
                message = '依赖下载超时，本次业务代码尚未执行。可稍后重试依赖准备；完整日志见执行记录。'
            else:
                lines = [line for line in message.splitlines() if line.strip()]
                message = '\n'.join(lines[-4:])[-MAX_DEPENDENCY_ERROR:]
            return {
                'success': False,
                'error': {**error, 'message': message},
                'data': {'phase': 'dependency_preparation', 'full_message_id': action_id},
            }
        encoded = json.dumps(result, ensure_ascii=False)
        if len(encoded) > MAX_TOOL_PREVIEW:
            return {
                'success': result.get('success') is not False,
                'data': {
                    **(
                        {'loaded_toolsets': data['loaded_toolsets']}
                        if isinstance(data, dict) and 'loaded_toolsets' in data
                        else {}
                    ),
                    'preview': encoded[:6000],
                    'full_message_id': action_id,
                    'read_more': '使用 read_history 按编号分页读取完整工具结果',
                },
                'error': result.get('error'),
                **({'search_policy': result['search_policy']} if 'search_policy' in result else {}),
            }
        return result

    def _shown(self, name: str, result: dict[str, object], action_id: str) -> dict[str, object]:
        if name == 'load_skill' and isinstance(data := result.get('data'), dict):
            result = {**result, 'data': {k: v for k, v in data.items() if k != 'instructions'}}
        shown = self._present(result, action_id, document=name in {'read_document', 'read_sheet'})
        if name in READ_TOOLS and 'source' in result:
            shown = {**shown, 'source': result['source']}
            allowance = self._read_share
            if name == 'read_sheet' and allowance is None:
                allowance = self.progress.tool_result_tokens
            if allowance is not None and tool_result_tokens(shown) > allowance:
                shown = {
                    'success': True,
                    'source': result['source'],
                    'data': {
                        'full_message_id': action_id,
                        'read_more': '使用 read_history 分页读取该文件的结果',
                        **(
                            {'next_row': result['data'].get('next_row')}
                            if name == 'read_sheet' and isinstance(result.get('data'), dict)
                            else {}
                        ),
                    },
                }
        self.progress.tool_result_tokens = max(0, self.progress.tool_result_tokens - tool_result_tokens(shown))
        return shown

    async def _dispatch(self, name: str, arguments: dict[str, object]) -> dict[str, object]:
        handlers: dict[str, Callable[[dict[str, object]], Awaitable[dict[str, object]]]] = {
            'get_current_time': self._get_current_time,
            'draft_work_schedule': self._draft_work_schedule,
            'load_tools': self._load_tools,
            'list_inputs': self._list_inputs,
            'inspect_file': self._inspect_file,
            'read_document': self._read_document,
            'read_sheet': self._read_sheet,
            'load_skill': self._load_skill,
            'request_input': self._request_input,
            'write_todos': self._write_todos,
            'read_history': self._read_history,
            'web_search': self._web_search,
            'run_python': self._run_python,
            'execute': self._execute,
            'write_file': self._write_file,
            'read_file': self._read_file,
            'list_files': self._list_files,
            'publish_outputs': self._publish_outputs,
        }
        handler = handlers.get(name)
        if handler is None:
            raise AppError('work_tool_unknown', '当前任务不支持该工具', 422)
        return await handler(arguments)

    @staticmethod
    def _success(data: object) -> dict[str, object]:
        return {'success': True, 'data': data, 'error': None}

    @property
    def can_draft_schedule(self) -> bool:
        return (
            has_capability(self.principal, 'work', 'create')
            and self.claim.payload.get('schedule_drafts_enabled', True) is True
        )

    async def _draft_work_schedule(self, arguments: dict[str, object]) -> dict[str, object]:
        if not self.can_draft_schedule:
            raise AppError('work_schedule_unavailable', '当前任务无法生成自动化计划', 409)
        try:
            draft = WorkScheduleDraft.model_validate(arguments)
        except ValueError:
            raise AppError('invalid_work_schedule', '请输入有效的指令、执行频率和北京时间', 422) from None
        configuration = AgentTaskConfiguration.model_validate(self.claim.payload['configuration'])
        plan = WorkScheduleConfig(
            model_id=configuration.model_id,
            skill_slugs=configuration.skill_slugs,
            **draft.model_dump(),
        )
        return self._success({'schedule_draft': plan.model_dump(mode='json')})

    async def _get_current_time(self, _arguments: dict[str, object]) -> dict[str, object]:
        return self._success(platform_time(utcnow()))

    async def _web_search(self, arguments: dict[str, object]) -> dict[str, object]:
        try:
            request = WebSearchRequest.model_validate(arguments)
        except ValueError:
            raise AppError('invalid_web_search', '请输入有效的搜索关键词、时间范围和结果数量', 422) from None
        search = self.context.web_search
        if search is None:
            error = AppError('web_search_unavailable', '联网搜索尚未配置，请联系管理员', 503)
            self.search_policy.failed(error)
            raise error
        self.search_policy.begin()
        try:
            result = await search.search(request)
        except AppError as error:
            self.search_policy.failed(error)
            raise
        return {
            'success': True,
            'data': result.model_dump(mode='json'),
            'error': None,
            'search_policy': self.search_policy.metadata(),
        }

    async def _list_inputs(self, _arguments: dict[str, object]) -> dict[str, object]:
        task = await self._detail()
        return self._success(
            {
                'goal': task.goal,
                'inputs': [
                    {**item.model_dump(mode='json'), 'workspace_path': f'inputs/{item.file_id.hex}/{item.name}'}
                    for item in task.inputs
                ],
                'artifacts': [item.model_dump(mode='json') for item in task.artifacts],
            }
        )

    @staticmethod
    def _file_result(info: FileInfo, path: str, data: dict[str, object]) -> dict[str, object]:
        return {
            'success': True,
            'data': {**data, 'file_id': str(info.id), 'workspace_path': path},
            'source': ['file:' + str(info.id)],
            'error': None,
        }

    async def _inspect_file(self, arguments: dict[str, object]) -> dict[str, object]:
        info, content, path = await self._file(str(arguments['file_id']))
        data = await asyncio.to_thread(self.context.reader.inspect, content, info.original_filename)
        return self._file_result(info, path, data)

    async def _read_document(self, arguments: dict[str, object]) -> dict[str, object]:
        info, content, path = await self._file(str(arguments['file_id']))
        budget = self._read_share or self.progress.tool_result_tokens
        if budget < MIN_DOCUMENT_RESULT_TOKENS:
            raise AppError('document_context_budget_exhausted', '剩余上下文不足以读取正文，请整理历史后再继续读取', 422)
        requested = arguments.get('limit')
        limit = (
            min(int(cast('int', requested)), max(1, budget // 32)) if requested is not None else max(1, budget // 32)
        )

        async def page(characters: int) -> dict[str, object]:
            data = await asyncio.to_thread(
                self.context.reader.read_document,
                content,
                info.original_filename,
                start=int(cast('int', arguments.get('start', 1))),
                limit=limit,
                offset=int(cast('int', arguments.get('offset', 0))),
                max_characters=characters,
            )
            data['read_mode'] = 'budgeted'
            return normalize_work_fact(self._file_result(info, path, data))

        maximum = min(131072, budget * 2)
        result = await page(maximum)
        size = tool_result_tokens(result)
        data = cast('dict[str, object]', result['data'])
        # Official summaries keep the latest AI/tool pair together. A partial
        # page must leave space for the next read, or that pair can occupy the
        # whole remaining window and prevent forward progress after summarizing.
        target = max(MIN_DOCUMENT_RESULT_TOKENS, budget // 2) if data['has_more'] or size > budget else budget
        if size <= target:
            return result
        # Parsed content is cached by immutable content hash. Fitting a page
        # repeats neither document parsing nor model calls.
        low, high = 1, maximum - 1
        fitted: dict[str, object] | None = None
        while low <= high:
            middle = (low + high) // 2
            candidate = await page(middle)
            if tool_result_tokens(candidate) <= target:
                fitted, low = candidate, middle + 1
            else:
                high = middle - 1
        if fitted is None:
            raise AppError('document_context_budget_exhausted', '剩余上下文不足以返回文档及来源，请整理历史后继续', 422)
        return fitted

    async def _read_sheet(self, arguments: dict[str, object]) -> dict[str, object]:
        info, content, path = await self._file(str(arguments['file_id']))
        data = await asyncio.to_thread(
            self.context.reader.read_sheet,
            content,
            info.original_filename,
            sheet=str(arguments.get('sheet', '')),
            start_row=int(cast('int', arguments.get('start_row', 1))),
            limit=int(cast('int', arguments.get('limit', 40))),
        )
        # The reader already bounds serialized bytes. Keep the largest whole-row
        # prefix that fits this call instead of slicing a second JSON preview.
        budget = self._read_share or self.progress.tool_result_tokens
        rows = data.get('rows')
        if not isinstance(rows, list):
            return self._file_result(info, path, data)
        start = int(cast('int', arguments.get('start_row', 1)))

        def page(count: int) -> dict[str, object]:
            values = {**data, 'read_mode': 'budgeted'}
            if count < len(rows):
                values.update(rows=rows[:count], next_row=start + count)
            return self._file_result(info, path, values)

        full = page(len(rows))
        if tool_result_tokens(full) <= budget:
            return full
        low, high = 1, len(rows) - 1
        fitted = None
        while low <= high:
            middle = (low + high) // 2
            candidate = page(middle)
            if tool_result_tokens(candidate) <= budget:
                fitted, low = candidate, middle + 1
            else:
                high = middle - 1
        # Keep a very wide first row in the step for read_history, not a fragment.
        return fitted if fitted is not None else page(1)

    @staticmethod
    def _skill_root(skill: SkillRevisionValue) -> str:
        # Stable paths survive continuation; each sandbox receives this Run's
        # frozen revision and inputs/ remains read-only to model processes.
        return f'inputs/skills/{skill.slug}'

    async def _skill_package(self, skill: SkillRevisionValue) -> ParsedSkillPackage:
        if skill.slug not in self._skill_packages:
            async with self.context.database.sessions() as session:
                package = await self.context.skills.frozen_package(session, self.principal.id, skill)
            self._skill_packages[skill.slug] = package
        return self._skill_packages[skill.slug]

    async def _load_skill(self, arguments: dict[str, object]) -> dict[str, object]:
        requested = str(arguments['name'])
        selection = skill_selection(self.claim.payload)
        item = next((item for item in selection.revisions if item.slug == requested), None)
        if item is None:
            raise AppError('skill_unavailable', '请使用当前任务已选择的技能', 422)
        tools = {}
        if arguments.get('groups'):
            loaded = await self._load_tools(arguments)
            tools = cast('dict[str, object]', loaded['data'])
        package = await self._skill_package(item)
        root = self._skill_root(item)
        requirements = {
            path: packages
            for path, content in package.files
            if path in {'requirements.txt', 'scripts/requirements.txt'}
            and (packages := self._preview_requirements(content))
        }
        return self._success(
            {
                'name': item.slug,
                'revision_id': str(item.revision_id),
                'workspace_path': root,
                'files': [{'path': path, 'size': len(content)} for path, content in package.files],
                **tools,
                **({'requirements': requirements} if requirements else {}),
                'usage': '技能正文已在系统消息中。文件路径相对于 /workspace，首次执行时自动就绪。'
                '直接使用已加载的工具，缺少工具时才调用 load_tools。'
                '使用 requirements 里与脚本对应的依赖作为 packages 参数。缺少所需清单时再查看包内依赖文件。'
                '输入目录只读，业务中间文件写入 working/，成果写入 outputs/。',
            }
        )

    @staticmethod
    def _preview_requirements(content: bytes) -> list[str]:
        if len(content) > MAX_SKILL_REQUIREMENTS_BYTES:
            return []
        try:
            lines = content.decode('utf-8-sig').splitlines()
            packages = [
                Requirement(line.partition(' #')[0].strip())
                for line in map(str.strip, lines)
                if line and not line.startswith('#')
            ]
        except (UnicodeError, InvalidRequirement):
            return []
        if len(packages) > MAX_SKILL_REQUIREMENTS or any(package.url for package in packages):
            return []
        return [str(package) for package in packages]

    async def _load_tools(self, arguments: dict[str, object]) -> dict[str, object]:
        requested = arguments.get('groups')
        if (
            not isinstance(requested, list)
            or not requested
            or len(requested) > len(WORK_TOOLSETS)
            or any(not isinstance(group, str) or group not in WORK_TOOLSETS for group in requested)
        ):
            raise AppError('invalid_work_toolset', '请使用当前提供的工具组名称', 422)
        groups = sorted(set(cast('list[str]', requested)))
        return self._success(
            {'loaded_toolsets': groups, 'tools': sorted({name for group in groups for name in WORK_TOOLSETS[group]})}
        )

    async def _request_input(self, arguments: dict[str, object]) -> dict[str, object]:
        return self._success({'question': str(arguments['question'])})

    async def _write_todos(self, arguments: dict[str, object]) -> dict[str, object]:
        values = arguments.get('todos', [])
        if not isinstance(values, list):
            raise AppError('invalid_work_plan', '任务清单格式无效', 422)
        plan = tuple(WorkPlanItem.model_validate(item).model_dump(mode='json') for item in values)
        self.progress.plan = plan
        return self._success({'todos': list(plan)})

    async def _read_history(self, arguments: dict[str, object]) -> dict[str, object]:
        async with self.context.database.sessions() as session:
            step = await self.context.tasks.cached_step(session, self.claim.resource_id, str(arguments['message_id']))
        if step is None or step.result is None:
            raise AppError('work_step_not_found', '当前任务中没有该执行记录', 404)
        result = {key: value for key, value in step.result.items() if not key.startswith('_workspace_')}
        if step.name == 'load_skill' and isinstance(data := result.get('data'), dict):
            result['data'] = {key: value for key, value in data.items() if key != 'instructions'}
        value = json.dumps(result, ensure_ascii=False)
        offset = max(0, int(cast('int', arguments.get('offset', 0))))
        limit = max(1, min(MAX_TOOL_PREVIEW, int(cast('int', arguments.get('limit', 2000)))))
        return self._success(
            {
                'content': value[offset : offset + limit],
                'total_characters': len(value),
                'next_offset': offset + limit if offset + limit < len(value) else None,
            }
        )

    async def _run_python(self, arguments: dict[str, object]) -> dict[str, object]:
        return await self._command(arguments, python=True)

    async def _execute(self, arguments: dict[str, object]) -> dict[str, object]:
        return await self._command(arguments, python=False)

    async def _command(self, arguments: dict[str, object], *, python: bool) -> dict[str, object]:
        packages = arguments.get('packages', [])
        if not isinstance(packages, list) or any(not isinstance(item, str) for item in packages):
            raise AppError('invalid_dependencies', '依赖列表格式无效', 422)
        sandbox = await self._sandbox()
        command = str(arguments['code' if python else 'command'])
        outcome = await sandbox.execute(
            command,
            kind='python' if python else 'shell',
            timeout=int(cast('int', arguments.get('timeout', 45))),
            packages=tuple(packages),
        )
        self._mutation_pending = True
        self._failure('execution', failed=outcome.exit_code != 0)
        try:
            await self._snapshot()
        except AppError as error:
            raise _CommandSnapshotError(error, outcome) from error
        return {
            'success': outcome.exit_code == 0,
            'data': asdict(outcome),
            'error': None
            if outcome.exit_code == 0
            else {'code': 'command_failed', 'message': '请根据真实执行错误修正后重试'},
        }

    async def _write_file(self, arguments: dict[str, object]) -> dict[str, object]:
        sandbox = await self._sandbox()
        self._mutation_pending = True
        await sandbox.write_file(str(arguments['path']), str(arguments['content']))
        await self._snapshot()
        self._failure('write_file', failed=False)
        return self._success({'path': str(arguments['path'])})

    async def _read_file(self, arguments: dict[str, object]) -> dict[str, object]:
        path = sandbox_path(str(arguments['path']))
        if self.session is None and path.startswith('inputs/skills/'):
            for skill in skill_selection(self.claim.payload).revisions:
                prefix = self._skill_root(skill) + '/'
                if path.startswith(prefix):
                    package = await self._skill_package(skill)
                    data = dict(package.files).get(path.removeprefix(prefix))
                    if data is not None and len(data) <= MAX_SKILL_TEXT_BYTES:
                        try:
                            return self._success({'content': data.decode('utf-8-sig')})
                        except UnicodeError:
                            pass
                    break
        return self._success({'content': await (await self._sandbox()).read_file(path)})

    async def _list_files(self, arguments: dict[str, object]) -> dict[str, object]:
        entries = await (await self._sandbox()).list_files(str(arguments.get('path', '.')))
        return self._success({'entries': list(entries)})

    async def _publish_outputs(self, _arguments: dict[str, object]) -> dict[str, object]:
        return await self._publish()

    @staticmethod
    def _label(name: str) -> str:
        return {
            'get_current_time': '查询当前时间',
            'draft_work_schedule': '生成自动化计划',
            'list_inputs': '查看任务资料',
            'inspect_file': '检查文件结构',
            'read_document': '读取文档',
            'read_sheet': '读取表格',
            'load_skill': '准备处理方法',
            'load_tools': '准备处理工具',
            'write_todos': '更新任务计划',
            'run_python': '处理数据与文件',
            'execute': '执行文件处理',
            'write_file': '整理工作文件',
            'read_file': '读取工作文件',
            'list_files': '查看工作目录',
            'publish_outputs': '检查并保存成果',
            'request_input': '等待补充信息',
            'read_history': '核对历史执行记录',
            'web_search': '搜索公开网页',
        }.get(name, '处理任务')

    async def deliver_ready_outputs(self) -> tuple[str, ...]:
        """Publish validated outputs before the final response, even if the provider stalls."""
        if (
            self._published is None
            and not self.blocking
            and self.session is not None
            and any(str(item.get('path', '')).startswith('outputs/') for item in self.workspace_files)
        ):
            await self.finalize_outputs()
        return self._published or ()

    async def finalize_outputs(self) -> None:
        if self.sandbox_decision == 'reject' or self._published is not None:
            return
        self.principal = await self.service.guard(self.claim)
        await self._restore_workspace()
        code_enabled = has_capability(self.principal, 'work', 'execute_code')
        has_outputs = any(str(item.get('path', '')).startswith('outputs/') for item in self.workspace_files)
        recovery = self.claim.payload.get('resume') is True or self._workspace_run_id == self.claim.id
        if self.session is None and (not code_enabled or not has_outputs or not recovery):
            return
        await self.service.guard(self.claim, code=True)
        await self._publish(required=False)

    async def close(self) -> None:
        if self.session is None:
            return
        sandbox, self.session = self.session, None
        error: str | None = None
        try:
            await sandbox.close()
        except Exception:
            error = '执行环境回收尚未确认，后台将继续清理'
        if self.lease_id is not None:
            async with self.context.database.sessions.begin() as session:
                await self.context.tasks.close_sandbox(
                    session,
                    self.lease_id,
                    self.claim.attempt_id,
                    status='cleanup_pending' if error else 'closed',
                    error=error,
                    sandbox_id=sandbox.id,
                )
