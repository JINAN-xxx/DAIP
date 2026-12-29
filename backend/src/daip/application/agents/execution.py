"""Official Agent integration for latest-config assistants and durable native accounting."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial
from pathlib import PurePosixPath
from typing import Protocol
from uuid import UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from daip.application.agents.attachments import AssistantAttachments
from daip.application.agents.skill_scripts import SCRIPT_TYPES, AssistantSkillScripts, ScriptRequest
from daip.application.agents.tool_provider import AssistantToolProvider, ToolReply
from daip.application.execution.admission import AdmissionIdentity, RunAdmission
from daip.application.execution.timeouts import remaining_seconds
from daip.application.knowledge.preparation import KnowledgePreparation
from daip.infrastructure.database import Database
from daip.modules.agents.public import (
    AgentService,
    AssistantConversations,
    AssistantConversationValue,
    AssistantExecutionSpec,
    AssistantRunValue,
)
from daip.modules.billing.public import UsageFactsPort, UsageService, lock_billing_admission
from daip.modules.files.public import AttachmentSummary, PreparedAttachment
from daip.modules.identity.public import IdentityService
from daip.modules.knowledge.public import Hit
from daip.modules.models.public import (
    AgentModelMessage,
    ModelBinding,
    ModelMessage,
    ModelProvider,
    ModelRequest,
    ModelService,
    ModelToolCall,
    SummaryPolicy,
    estimate_messages,
    input_budget_for,
)
from daip.modules.skills.public import SkillSelection, platform_skill_id, require_frozen_available
from daip.runtime.contracts import TERMINAL_STATUSES, ClaimedRun, RunSnapshot
from daip.runtime.runs import RunStore
from daip.shared.agent import AgentSettings
from daip.shared.errors import AppError
from daip.shared.platform_permissions import has_capability, require_capability, require_execution_capabilities
from daip.shared.principal import Principal
from daip.shared.text import storage_text

logger = logging.getLogger(__name__)
MAX_MEMORY_SOURCE_REFS = 4096
SummaryWriter = Callable[[tuple[ModelMessage, ...]], Awaitable[str]]
ModelStart = Callable[[], Awaitable[None]]


class AssistantAgentFactory(Protocol):
    def __call__(
        self,
        provider: ModelProvider,
        thread_id: str,
        settings: AgentSettings,
        summarizer: SummaryWriter | None,
        on_model_start: ModelStart,
        *,
        persistent: bool,
    ) -> AbstractAsyncContextManager[ModelProvider]: ...


class AssistantAgentService:
    def __init__(  # noqa: PLR0913, PLR0917 - explicit business resources and adapter factory
        self,
        database: Database,
        agents: AgentService,
        store: AssistantConversations,
        models: ModelService,
        identity: IdentityService,
        runs: RunStore,
        admission: RunAdmission,
        usage: UsageService,
        knowledge: KnowledgePreparation,
        factory: AssistantAgentFactory,
        cleanup: Callable[[str], Awaitable[None]],
        policy: SummaryPolicy,
        *,
        input_tokens: int | None,
        timeout_seconds: float,
        attachments: AssistantAttachments,
        usage_facts: UsageFactsPort,
    ) -> None:
        self.database, self.agents, self.store = database, agents, store
        self.models, self.identity, self.runs, self.admission = models, identity, runs, admission
        self.usage, self.knowledge, self.factory, self.cleanup = usage, knowledge, factory, cleanup
        self.policy, self.input_tokens, self.timeout_seconds = policy, input_tokens, timeout_seconds
        self.attachments = attachments
        self.usage_facts = usage_facts
        self.scripts: AssistantSkillScripts | None = None
        self.model_executor: Callable[[UUID], Awaitable[None]] | None = None

    @staticmethod
    def thread(owner_id: UUID, agent_id: UUID, conversation_id: UUID) -> str:
        return f'agent_chat:{owner_id}:{agent_id}:{conversation_id}'

    async def validate_skills(
        self, session: AsyncSession, skill_owner_id: UUID, skills: SkillSelection, *, plaza: bool
    ) -> None:
        try:
            if plaza and any(platform_skill_id(skill.slug) is None for skill in skills.revisions):
                publisher = await self.identity.principal_for_user(session, skill_owner_id)
                require_capability(publisher, 'skills', 'use')
            await require_frozen_available(session, skill_owner_id, skills)
        except AppError as error:
            if plaza:
                raise AppError(
                    'skill_unavailable', '该广场助手绑定的技能已停用或不可用，请联系发布者处理', 422
                ) from error
            raise

    def _input_budget(self, binding: ModelBinding) -> int | None:
        return input_budget_for(
            input_budget=self.input_tokens,
            context_window_tokens=binding.context_window_tokens,
            max_output_tokens=binding.output_reservation_tokens,
        )

    def settings(
        self,
        binding: ModelBinding,
        messages: tuple[ModelMessage, ...],
        *,
        message_ids: tuple[str, ...],
        previous: AssistantExecutionSpec | None = None,
        checkpoint_id: str | None = None,
        base_run_id: UUID | None = None,
        sequence: int = 0,
        history_sources: list[dict[str, object]] | None = None,
    ) -> AssistantExecutionSpec:
        prefix = tuple(message for message in messages if message.role in {'system', 'developer'})
        current = messages[-1]
        budget = self._input_budget(binding)
        if budget is not None and estimate_messages((*prefix, current)) > budget:
            raise AppError('context_input_too_long', '本轮配置、资料和问题超过模型输入容量，请缩短内容', 422)
        policy = self.policy.resolve(
            input_budget=budget,
            model_window_tokens=binding.context_window_tokens,
            model_max_output_tokens=binding.max_output_tokens,
            prefix_tokens=estimate_messages(prefix),
            current_tokens=estimate_messages((current,)),
        )
        reservation = sum(
            len(message.content.encode()) + 16 + sum(image.estimated_tokens for image in message.images)
            for message in messages
        )
        if checkpoint_id:
            if previous is None or previous.completion is None:
                raise AppError('assistant_memory_unavailable', '助手记忆状态不完整，请新建对话', 409)
            reservation += previous.completion.context_reservation_tokens
        elif budget is not None and estimate_messages(messages) > budget:
            raise AppError('context_input_too_long', '本次消息超过模型输入容量，请缩短历史或内容', 422)
        return AssistantExecutionSpec(
            version=1,
            reservation_input_tokens=reservation,
            base_checkpoint_id=checkpoint_id,
            expected_head=checkpoint_id,
            base_run_id=base_run_id,
            incremental=checkpoint_id is not None,
            message_ids=message_ids,
            trigger_tokens=policy.trigger_tokens,
            keep_tokens=policy.keep_tokens,
            summary_output_tokens=policy.output_tokens,
            summary_input_tokens=policy.input_tokens,
            input_budget=budget,
            sequence=sequence,
            history_sources=history_sources or [],
            summary_used=previous.summary_used if previous else False,
        )

    async def prepare(
        self,
        session: AsyncSession,
        principal: Principal,
        value: AssistantConversationValue,
        binding: ModelBinding,
        messages: tuple[ModelMessage, ...],
        request_id: UUID,
        sequence: int,
        *,
        attachments: tuple[PreparedAttachment, ...] = (),
        api: bool = False,
        reference_message_index: int | None = None,
    ) -> tuple[tuple[ModelMessage, ...], AssistantExecutionSpec]:
        row = await self.store.authorize(session, principal, value.info.id, lock=True, api=api)
        if row.runtime_version != 1:
            raise AppError('assistant_memory_legacy', '旧对话保留查看，请新建对话使用自动记忆', 409)
        previous = await self.store.snapshot(session, row.memory_run_id) if row.memory_run_id else None
        if bool(row.checkpoint_id) != bool(previous) or (previous and previous.checkpoint_id != row.checkpoint_id):
            raise AppError('assistant_memory_unavailable', '助手记忆状态不一致，请新建对话', 409)
        sources = previous.execution.history_sources + previous.knowledge if previous else []
        # Source dependency records need identities, never another copy of retrieved plaintext.
        by_chunk = {str(item['chunk_id']): {**item, 'content': ''} for item in sources}
        if len(by_chunk) > MAX_MEMORY_SOURCE_REFS:
            raise AppError('assistant_memory_sources_limit', '本次会话引用资料过多，请新建对话', 422)
        history_sources = list(by_chunk.values())
        source_owner = principal
        if value.info.plaza and history_sources:
            if (
                previous is None
                or value.plaza_version is None
                or previous.execution.plaza_version != value.plaza_version
            ):
                raise AppError('assistant_history_source_unavailable', '广场知识授权已更新，请新建对话', 409)
            source_owner = await self.knowledge.assistant_sources(
                session, principal, value.info.id, value.plaza_version, value.config.knowledge_base_ids
            )
        await self.validate_sources(session, source_owner, value.config.knowledge_base_ids, history_sources)
        file_records = previous.execution.history_files if previous else []
        by_file = {item.file_id: item for item in [*file_records, *(item.summary for item in attachments)]}
        if len(by_file) > MAX_MEMORY_SOURCE_REFS:
            raise AppError('assistant_memory_files_limit', '会话附件过多，请新建对话', 422)
        await self.attachments.validate(session, principal, list(by_file.values()), binding)
        accepted_sequence = previous.execution.sequence if previous else 0
        failed = (
            await self.store.failed_user_inputs(session, row, accepted_sequence, sequence)
            if sequence > accepted_sequence + 1
            else []
        )
        recovered: list[tuple[UUID, ModelMessage]] = []
        budget = self._input_budget(binding)
        remaining = budget - estimate_messages(messages) if budget is not None else None
        for failed_request_id, content in failed:
            message = ModelMessage('user', content)
            cost = estimate_messages((message,))
            if remaining is not None:
                if cost > remaining:
                    break
                remaining -= cost
            recovered.append((failed_request_id, message))
        recovered.reverse()
        ids = (
            *(f'prefix:{index}' for index in range(len(messages) - 1)),
            *(str(uuid5(row.id, str(failed_request_id))) for failed_request_id, _ in recovered),
            str(uuid5(row.id, str(request_id))),
        )
        messages = (*messages[:-1], *(message for _, message in recovered), messages[-1])
        metadata = self.settings(
            binding,
            messages,
            message_ids=ids,
            previous=previous.execution if previous else None,
            checkpoint_id=row.checkpoint_id,
            base_run_id=row.memory_run_id,
            sequence=sequence,
            history_sources=history_sources,
        )
        return messages, metadata.model_copy(
            update={
                'history_files': list(by_file.values()),
                'plaza_version': value.plaza_version,
                'api_conversation_id': row.id if api else None,
                'reference_message_index': reference_message_index,
            }
        )

    async def validate_sources(
        self, session: AsyncSession, principal: Principal, allowed: list[UUID], records: list[dict[str, object]]
    ) -> None:
        if not records:
            return
        hits = [Hit.model_validate(item) for item in records]
        if any(hit.knowledge_base_id not in allowed for hit in hits):
            raise AppError('assistant_history_source_unavailable', '历史回答的知识资料已移出助手，请新建对话', 409)
        visible = await self.knowledge.visible_hits(session, principal, hits)
        if len(visible) != len(hits):
            raise AppError('assistant_history_source_unavailable', '历史回答的知识资料权限已变化，请新建对话', 409)
        for base_id in sorted({hit.knowledge_base_id for hit in hits}):
            await self.knowledge.knowledge.require(session, principal, base_id)

    async def guard(self, claim: ClaimedRun) -> None:
        async with self.database.sessions.begin() as session:
            if claim.resource_type in {'assistant_skill_model', 'assistant_tool_model'}:
                await self._guard_tool_followup(session, claim)
                return
            if claim.resource_type == 'agent_summary':
                link = await self.agents.summary_for_run(session, claim.id)
                if link is None or link.parent_run_id != claim.resource_id or link.owner_id != claim.owner_id:
                    raise AppError('assistant_summary_stale', '助手摘要执行身份已失效', 409)
                await self.runs.lock_execution(session, link.parent_run_id, link.parent_attempt_id, allow_cancel=False)
                parent = await self.runs.projection(session, link.parent_run_id)
                frozen = await self.store.snapshot(session, parent.id)
                if parent.resource_type == 'agent_invocation':
                    if frozen.execution.api_conversation_id != link.conversation_id:
                        raise AppError('assistant_summary_stale', '助手摘要执行身份已失效', 409)
                    await self.knowledge.keys.authorize_run(
                        session,
                        parent.id,
                        scope='agents:invoke',
                        agent_id=parent.resource_id,
                    )
                elif parent.resource_type != 'agent_chat' or parent.resource_id != link.conversation_id:
                    raise AppError('assistant_summary_stale', '助手摘要执行身份已失效', 409)
                payload = await self.runs.resource_payload(session, parent.id, parent.resource_type, parent.resource_id)
                await self._guard(
                    session, parent.id, claim.owner_id, link.conversation_id, ModelRequest.model_validate(payload)
                )
                return
            if claim.resource_type == 'agent_query_rewrite':
                await self._guard_query_rewrite(session, claim)
                return
            request = ModelRequest.model_validate(claim.payload)
            await self._guard(
                session,
                claim.id,
                claim.owner_id,
                claim.resource_id if claim.resource_type == 'agent_chat' else None,
                request,
                require_enabled=claim.resource_type != 'agent_preview',
            )

    async def _guard_query_rewrite(self, session: AsyncSession, claim: ClaimedRun) -> None:
        principal = await self.identity.principal_for_user(session, claim.owner_id)
        request = ModelRequest.model_validate(claim.payload)
        await self.store.authorize(session, principal, claim.resource_id)
        await self.models.bindings.resolve(session, request.binding.model_id)

    async def _guard_tool_followup(self, session: AsyncSession, claim: ClaimedRun) -> None:
        child = ModelRequest.model_validate(claim.payload)
        if child.parent_run_id != claim.resource_id or child.parent_attempt_id is None:
            raise AppError('execution_lost', '助手执行权已失效', 409)
        await self.runs.lock_execution(session, claim.resource_id, child.parent_attempt_id, allow_cancel=False)
        parent = await self.runs.projection(session, claim.resource_id)
        if parent.resource_type not in {'agent_chat', 'agent_invocation', 'agent_preview'}:
            raise AppError('execution_lost', '助手执行权已失效', 409)
        payload = await self.runs.resource_payload(session, parent.id, parent.resource_type, parent.resource_id)
        principal = await self.identity.principal_for_user(session, claim.owner_id)
        if parent.resource_type == 'agent_invocation':
            if 'skills' in child.required_modules:
                require_capability(principal, 'skills', 'use')
            if 'knowledge' in child.required_modules:
                require_capability(principal, 'knowledge', 'query')
            await self.knowledge.keys.authorize_run(
                session, parent.id, scope='agents:invoke', agent_id=parent.resource_id
            )
        elif parent.resource_type == 'agent_preview':
            require_execution_capabilities(
                principal,
                parent.resource_type,
                skills='skills' in child.required_modules,
                knowledge='knowledge' in child.required_modules,
            )
        else:
            require_execution_capabilities(principal, parent.resource_type)
        await self._guard(
            session,
            parent.id,
            claim.owner_id,
            parent.resource_id if parent.resource_type == 'agent_chat' else None,
            ModelRequest.model_validate(payload),
            require_enabled=parent.resource_type != 'agent_preview',
        )

    async def _guard(
        self,
        session: AsyncSession,
        run_id: UUID,
        owner_id: UUID,
        conversation_id: UUID | None,
        request: ModelRequest,
        *,
        require_enabled: bool = True,
    ) -> None:
        principal = await self.identity.principal_for_user(session, owner_id)
        frozen = await self.store.snapshot(session, run_id)
        api = frozen.execution.api_conversation_id is not None
        conversation_id = frozen.execution.api_conversation_id or conversation_id
        source_owner = principal
        skill_owner_id = owner_id
        plaza = False
        if conversation_id is not None:
            row = await self.store.authorize(session, principal, conversation_id, api=api)
            if (
                row.agent_id != frozen.agent_id
                or row.checkpoint_id != frozen.execution.expected_head
                or row.memory_run_id != frozen.execution.base_run_id
            ):
                raise AppError('assistant_memory_changed', '助手记忆状态已变化，请重新发送', 409)
            plaza = row.plaza
        if plaza:
            current = await self.store.current(session, principal, frozen.agent_id, plaza=True, load_skills=False)
            if current.config.execution_config() != frozen.config.execution_config():
                raise AppError('assistant_configuration_changed', '广场助手已更新，请重新发送', 409)
            skill_owner_id = current.skill_owner_id
            base_ids = current.config.knowledge_base_ids
            if base_ids:
                assert conversation_id is not None
                if frozen.execution.plaza_version is None:
                    raise AppError('assistant_plaza_knowledge_revoked', '广场知识授权已变化，请重新发送', 409)
                source_owner = await self.knowledge.assistant_sources(
                    session, principal, conversation_id, frozen.execution.plaza_version, base_ids
                )
        else:
            if api:
                assert row.api_application_id is not None
                agent = await self.agents.require_enabled_application(
                    session,
                    principal,
                    frozen.agent_id,
                    row.api_application_id,
                )
            else:
                agent = await self.agents.get(session, principal, frozen.agent_id)
            if require_enabled and not agent.enabled:
                raise AppError('assistant_disabled', '助手已停用，请重新启用后发送', 409)
            base_ids = agent.knowledge_base_ids
        await self.validate_skills(session, skill_owner_id, frozen.skills, plaza=plaza)
        await self.attachments.validate(session, principal, frozen.execution.history_files, request.binding)
        await self.models.bindings.resolve(session, request.binding.model_id)
        await self.validate_sources(
            session, source_owner, base_ids, frozen.execution.history_sources + frozen.knowledge
        )
        for base_id in frozen.config.knowledge_base_ids:
            await self.knowledge.knowledge.require(session, source_owner, base_id)

    @asynccontextmanager
    async def provider(
        self, claim: ClaimedRun, request: ModelRequest, provider: ModelProvider, on_model_start: ModelStart
    ) -> AsyncIterator[ModelProvider]:
        async with self.database.sessions() as session:
            frozen = await self.store.snapshot(session, claim.id)
        conversation_id = frozen.execution.api_conversation_id
        if claim.resource_type == 'agent_chat':
            conversation_id = claim.resource_id
        if (
            claim.resource_type in {'agent_chat', 'agent_preview', 'agent_invocation'}
            and self.model_executor is not None
            and callable(getattr(provider, 'stream_agent', None))
        ):
            script = (
                await self._script_tool(claim, request, conversation_id, frozen)
                if frozen.skills.revisions and (conversation_id is not None or claim.resource_type == 'agent_preview')
                else None
            )
            provider = AssistantToolProvider(
                provider,
                lambda messages, step, tools, uses_script: self._tool_followup(
                    claim, request, messages, step, tools, uses_script=uses_script
                ),
                script=script,
            )
        persistent = conversation_id is not None
        thread_id = self.thread(claim.owner_id, frozen.agent_id, conversation_id) if conversation_id else str(claim.id)
        async with self.factory(
            provider,
            thread_id,
            frozen.execution,
            (lambda messages: self.summarize(claim, request, messages)) if persistent else None,
            on_model_start,
            persistent=persistent,
        ) as agent:
            yield agent

    async def _guard_script(self, claim: ClaimedRun, request: ModelRequest) -> None:
        await self.guard(claim)
        async with self.database.sessions.begin() as session:
            current_user = await self.identity.principal_for_user(session, claim.owner_id)
            require_capability(current_user, 'agents', 'execute_skill')
            if claim.resource_type == 'agent_preview':
                require_execution_capabilities(
                    current_user, 'agent_preview', skills=True, knowledge='knowledge' in request.required_modules
                )
            await self.runs.lock_execution(session, claim.id, claim.attempt_id, allow_cancel=False)
            if claim.resource_type == 'agent_invocation':
                require_capability(current_user, 'skills', 'use')
                await self.knowledge.keys.authorize_run(
                    session, claim.id, scope='agents:invoke', agent_id=claim.resource_id
                )

    async def _script_stage(self, claim: ClaimedRun, status: str, record: dict[str, object] | None = None) -> None:
        async with self.database.sessions.begin() as session:
            await self.runs.lock_execution(session, claim.id, claim.attempt_id, allow_cancel=False)
            snapshot = await self.runs.projection(session, claim.id)
            result: dict[str, object] = {**(snapshot.result or {}), 'skill_execution': status}
            if claim.resource_type == 'agent_preview' and record is not None:
                previous = result.get('skill_results', [])
                if not isinstance(previous, list):
                    raise AppError('assistant_script_result_invalid', '技能调试记录无效', 409)
                result['skill_results'] = [*previous, {**record, 'status': status}]
            if not await self.runs.project(
                session,
                claim.id,
                claim.attempt_id,
                snapshot.text,
                snapshot.reasoning,
                result=result,
            ):
                raise AppError('execution_lost', '助手执行权已失效', 409)

    async def _script_tool(
        self, claim: ClaimedRun, request: ModelRequest, conversation_id: UUID | None, frozen: AssistantRunValue
    ) -> tuple[ToolReply, str] | None:
        scripts = self.scripts
        if scripts is None or self.model_executor is None or request.execution_deadline is None:
            return None
        deadline = request.execution_deadline
        preview = claim.resource_type == 'agent_preview'
        async with self.database.sessions() as session:
            principal = await self.identity.principal_for_user(session, claim.owner_id)
            if not has_capability(principal, 'agents', 'execute_skill'):
                return None
            if preview:
                # A saved draft has a frozen skill selection but no conversation or published version.
                if frozen.agent_id != claim.resource_id or frozen.owner_id != principal.id:
                    raise AppError('agent_not_found', '智能助手不存在', 404)
                owner_id = principal.id
                attachments: list[AttachmentSummary] = []
            else:
                assert conversation_id is not None
                conversation = await self.store.authorize(
                    session, principal, conversation_id, api=claim.resource_type == 'agent_invocation'
                )
                current = await self.store.current(
                    session, principal, frozen.agent_id, plaza=conversation.plaza, load_skills=False
                )
                owner_id = current.skill_owner_id
                attachments = await self.store.turn_attachments(session, conversation_id, claim.id)
            available = []
            for skill in frozen.skills.revisions:
                package = await scripts.skills.frozen_package(session, owner_id, skill)
                if any(PurePosixPath(path).suffix.lower() in SCRIPT_TYPES for path, _ in package.files):
                    available.append(skill.slug)
        if not available:
            return None

        guard = partial(self._guard_script, claim, request)
        stage = partial(self._script_stage, claim)

        async def invoke(call: ModelToolCall) -> dict[str, object]:
            await guard()
            record: dict[str, object] = {}
            try:
                arguments = ScriptRequest.parse(call.arguments)
                if preview:
                    record = {'skill': storage_text(arguments.skill), 'script': storage_text(arguments.script)}
                if arguments.skill not in available:
                    raise AppError('skill_unavailable', '所选技能没有可执行的脚本', 422)
                stdout, files = await scripts.execute(
                    claim,
                    principal,
                    owner_id,
                    frozen.skills,
                    attachments,
                    arguments,
                    conversation_id=conversation_id,
                    deadline=deadline,
                    guard=guard,
                    stage=stage,
                )
            except AppError as error:
                if error.status_code not in {409, 422, 503} or error.code in {'execution_lost', 'work_execution_lost'}:
                    raise
                record.update(code=error.code, error=storage_text(error.message))
                if preview and error.code == 'assistant_script_failed' and error.details:
                    record.update({k: v for k, v in error.details.items() if k in {'output', 'stderr'} and v})
                await stage('failed', record)
                return {'error': error.message}
            await stage('completed', {**record, 'output': stdout})
            return {'output': stdout, 'files': [item.original_filename for item in files]}

        context = (
            '可运行的技能标识：'
            + ', '.join(available)
            + '。仅在任务需要实际执行时按技能说明选择包内脚本，使用 run_skill_script。'
            + '如果任务需要多步查询，请根据工具结果继续调用脚本，完成查询后再用实际结果回答。'
            + '追问只修改部分条件时，沿用用户未修改的条件。优先查询符合当前条件的结果，避免重复查询。'
        )
        if attachments:
            paths = [
                f'inputs/attachments/{index}/{file.original_filename}' for index, file in enumerate(attachments, 1)
            ]
            context += ' 当前消息附件路径：' + json.dumps(paths, ensure_ascii=False)
        return invoke, context

    async def _tool_followup(
        self,
        parent: ClaimedRun,
        request: ModelRequest,
        messages: tuple[AgentModelMessage, ...],
        step: int,
        tools: tuple[dict[str, object], ...],
        *,
        uses_script: bool,
    ) -> tuple[AgentModelMessage, str]:
        error = (
            AppError('assistant_script_reply_failed', '技能已执行，模型整理结果时失败', 502)
            if uses_script
            else AppError('assistant_tool_reply_failed', '已查询时间，模型整理结果时失败', 502)
        )
        if step == 0:
            error = AppError('assistant_tool_reply_failed', '未能重新生成有效的工具请求，请重试', 502)
        executor = self.model_executor
        assert executor is not None
        estimate = sum(len(message.model_dump_json().encode()) for message in messages)
        binding = request.binding
        budget = input_budget_for(
            input_budget=self.input_tokens,
            context_window_tokens=binding.context_window_tokens,
            max_output_tokens=binding.output_reservation_tokens,
        )
        if budget is not None and estimate > budget:
            raise AppError('context_input_too_long', '工具结果与对话上下文超过模型容量', 422)
        async with self.database.sessions.begin() as session:
            await self.runs.lock_execution(session, parent.id, parent.attempt_id, allow_cancel=False)
            if not uses_script:
                snapshot = await self.runs.projection(session, parent.id)
                await self.runs.project(
                    session,
                    parent.id,
                    parent.attempt_id,
                    snapshot.text,
                    snapshot.reasoning,
                    result={**(snapshot.result or {}), 'used_tool_followup': True},
                )
            key_id = await self._invocation_key(session, parent)
            child = await self.admission.reserve(
                session,
                identity=AdmissionIdentity(
                    owner_id=parent.owner_id,
                    billing_owner_id=parent.billing_owner_id or parent.owner_id,
                    key_id=key_id,
                ),
                resource_type='assistant_skill_model' if uses_script else 'assistant_tool_model',
                resource_id=parent.id,
                client_request_id=uuid5(parent.id, f'assistant-tool-followup:{step}'),
                fingerprint=str(parent.attempt_id),
                request=ModelRequest(
                    binding=binding,
                    messages=(),
                    agent_messages=messages,
                    tools=tools,
                    required_modules=request.required_modules,
                    parent_run_id=parent.id,
                    parent_attempt_id=parent.attempt_id,
                    execution_deadline=request.execution_deadline,
                ),
                input_token_estimate=estimate,
                usage_source=parent.resource_type,
                count_request=False,
            )
        try:
            await executor(child.id)
            while True:
                async with self.database.sessions() as session:
                    result = await self.runs.projection(session, child.id)
                if result.status in TERMINAL_STATUSES:
                    break
                await asyncio.sleep(0.1)
            if result.status != 'completed' or result.finish_reason is None:
                raise error
            message = (result.result or {}).get('agent_message_json')
            if not isinstance(message, str):
                raise error
            return AgentModelMessage.model_validate_json(message), result.finish_reason
        except BaseException:
            async with self.database.sessions.begin() as session:
                _, release = await self.runs.cancel(session, child.id, parent.owner_id)
                if release:
                    await self.usage.settle(session, child.id, rejected_before_execution=True)
            raise

    async def _invocation_key(self, session: AsyncSession, parent: ClaimedRun) -> UUID | None:
        if parent.resource_type != 'agent_invocation':
            return None
        await self.knowledge.keys.authorize_run(session, parent.id, scope='agents:invoke', agent_id=parent.resource_id)
        origin = await self.usage_facts.invocation_identity(session, parent.id)
        if origin is None or origin.key_id is None or origin.user_id != parent.owner_id:
            raise AppError('invocation_unavailable', '助手调用授权已失效', 401)
        return origin.key_id

    async def summarize(self, parent: ClaimedRun, request: ModelRequest, messages: tuple[ModelMessage, ...]) -> str:
        child_id: UUID | None = None
        try:
            await self.guard(parent)
            async with self.database.sessions.begin() as session:
                await lock_billing_admission(session)
                await self.runs.lock_execution(session, parent.id, parent.attempt_id, allow_cancel=False)
                frozen = await self.store.snapshot(session, parent.id)
                prior = await self.agents.summary_for_parent(session, parent.id)
                if prior is not None:
                    if prior.parent_attempt_id != parent.attempt_id:
                        raise AppError('assistant_summary_stale', '助手摘要所属执行已失效', 409)
                    child_id = prior.run_id
                else:
                    binding = request.binding.model_copy(
                        update={
                            'max_output_tokens': frozen.execution.summary_output_tokens,
                            'options': request.binding.options.model_copy(
                                update={'temperature': 0.0, 'provider_output_default': False}
                            ),
                        }
                    )
                    budget = input_budget_for(
                        input_budget=frozen.execution.summary_input_tokens,
                        context_window_tokens=binding.context_window_tokens,
                        max_output_tokens=binding.max_output_tokens,
                    )
                    if budget is not None and estimate_messages(messages) > budget:
                        raise AppError(
                            'assistant_summary_input_too_long', '待整理历史超过摘要模型容量，请调整模型或新建对话', 422
                        )
                    principal = await self.identity.principal_for_user(session, parent.owner_id)
                    require_execution_capabilities(principal, 'agent_summary')
                    key_id = await self._invocation_key(session, parent)
                    child = await self.admission.reserve(
                        session,
                        identity=AdmissionIdentity(
                            owner_id=parent.owner_id,
                            billing_owner_id=parent.billing_owner_id or parent.owner_id,
                            key_id=key_id,
                        ),
                        resource_type='agent_summary',
                        resource_id=parent.id,
                        client_request_id=uuid5(parent.id, 'assistant-summary-v1'),
                        fingerprint=str(parent.attempt_id),
                        request=ModelRequest(
                            binding=binding,
                            messages=messages,
                            required_modules=request.required_modules,
                            execution_deadline=request.execution_deadline,
                        ),
                    )
                    await self.agents.attach_summary(
                        session,
                        parent,
                        child.id,
                        conversation_id=frozen.execution.api_conversation_id or parent.resource_id,
                    )
                    child_id = child.id

            async def wait_result() -> RunSnapshot:
                while True:
                    async with self.database.sessions() as session:
                        child = await self.runs.projection(session, child_id)
                    if child.status in TERMINAL_STATUSES:
                        return child
                    await asyncio.sleep(0.05)

            result = await asyncio.wait_for(
                wait_result(), timeout=remaining_seconds(request.execution_deadline, self.timeout_seconds)
            )
            if result.status != 'completed' or result.finish_reason != 'stop' or not result.text.strip():
                raise AppError('assistant_summary_failed', '助手历史整理未完成，本次未重复调用，可重新发送', 502)
            return result.text
        except BaseException:
            if child_id is not None:
                async with self.database.sessions.begin() as session:
                    _, release = await self.runs.cancel(session, child_id, parent.owner_id)
                    if release:
                        await self.usage.settle(session, child_id, rejected_before_execution=True)
            raise

    async def finish(self, session: AsyncSession, snapshot: RunSnapshot, result: dict[str, object] | None) -> None:
        accepted = snapshot.status == 'completed' and bool(snapshot.text.strip())
        await self.store.finish(session, snapshot.id, result, accepted=accepted)

    async def reconcile(self) -> None:
        async with self.database.sessions() as session:
            orphans = await self.agents.orphan_summaries(session)
        for child_id, owner_id in orphans:
            async with self.database.sessions.begin() as session:
                _, release = await self.runs.cancel(session, child_id, owner_id)
                if release:
                    await self.usage.settle(session, child_id, rejected_before_execution=True)

    async def cleanup_checkpoints(self) -> None:
        deadline = asyncio.get_running_loop().time() + 30
        async with self.database.sessions() as session:
            candidates = await self.store.deleted_checkpoints(session)
        for conversation_id, owner_id in candidates:
            if asyncio.get_running_loop().time() >= deadline:
                break
            async with self.database.sessions.begin() as session:
                if await self.runs.has_active(session, conversation_id):
                    continue
                agent_id = await self.agents.conversation_agent(session, conversation_id, owner_id)
                if agent_id is None or not await self.store.cleanup_state(session, conversation_id, owner_id):
                    continue
            try:
                await asyncio.wait_for(
                    self.cleanup(self.thread(owner_id, agent_id, conversation_id)),
                    timeout=max(0.001, deadline - asyncio.get_running_loop().time()),
                )
            except (AppError, TimeoutError):
                logger.warning('Assistant checkpoint cleanup deferred conversation_id=%s', conversation_id)
                continue
            async with self.database.sessions.begin() as session:
                await self.store.cleanup_state(session, conversation_id, owner_id, cleaned=True)
