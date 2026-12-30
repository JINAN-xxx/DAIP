"""Durable, paid-call-idempotent retrieval before final model admission."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from daip.application.execution.admission import RunAdmission
from daip.application.execution.content_access import require_preview_script_access
from daip.application.execution.lifecycle import RunLifecycle
from daip.application.knowledge.retrieval_execution import RetrievalExecution, rerank_batches, rerank_binding
from daip.infrastructure.database import Database
from daip.modules.agents.public import AssistantConversations
from daip.modules.billing.public import UsageService, lock_billing_admission
from daip.modules.chat.public import ChatService
from daip.modules.developer.public import ApplicationService, DeveloperIdentity, KeyService
from daip.modules.knowledge.public import (
    BuildStore,
    Hit,
    KnowledgeService,
    PreparationInfo,
    PreparedKnowledge,
    QueryRequest,
    RetrievalAdmission,
    RetrievalState,
    RetrievalStore,
    VectorPort,
    binding_fingerprint,
    fingerprint,
)
from daip.modules.models.public import ModelBinding, ModelRequest, ModelService
from daip.runtime.contracts import RunSnapshot
from daip.runtime.runs import RunStore
from daip.shared.errors import AppError
from daip.shared.platform_permissions import require_capability, require_execution_capabilities
from daip.shared.principal import Principal

MAX_QUERY_CHARACTERS = 8000


@dataclass(frozen=True)
class PreparationStart:
    owner_id: UUID
    resource_type: str
    resource_id: UUID
    request_id: UUID
    value: str
    request: dict[str, object]
    base_ids: list[UUID]
    dependencies: dict[str, object]
    namespace_id: UUID | None = None


@dataclass(frozen=True)
class PreparationCallbacks:
    finalize: Callable[[AsyncSession, RetrievalState, PreparedKnowledge], Awaitable[RunSnapshot]]
    check_dependencies: Callable[[AsyncSession, RetrievalState], Awaitable[None]]
    on_terminal: Callable[[AsyncSession, RetrievalState], Awaitable[None]] | None = None


class KnowledgePreparation:
    def __init__(  # noqa: PLR0913 - explicit service owners and independent retrieval budgets
        self,
        database: Database,
        knowledge: KnowledgeService,
        models: ModelService,
        runs: RunStore,
        usage: UsageService,
        keys: KeyService,
        applications: ApplicationService,
        vectors: VectorPort,
        rerank_batch_tokens: int,
        *,
        admission: RunAdmission,
        resource_guard: Callable[[AsyncSession, RetrievalState], Awaitable[None]] | None = None,
        query_timeout_seconds: float = 60,
        rerank_timeout_seconds: float = 20,
        embedding_timeout_seconds: float = 30,
    ) -> None:
        self.database, self.knowledge, self.models, self.runs = database, knowledge, models, runs
        self.usage, self.keys, self.vectors = usage, keys, vectors
        self.applications, self.admission = applications, admission
        self.query_timeout_seconds = query_timeout_seconds
        self.rerank_timeout_seconds = rerank_timeout_seconds
        self.embedding_timeout_seconds = embedding_timeout_seconds
        self.store, self.steps = RetrievalStore(knowledge), BuildStore(knowledge)
        self.execution = RetrievalExecution(
            database,
            self.store,
            self.steps,
            runs,
            admission,
            rerank_batch_tokens=rerank_batch_tokens,
            check_access=self.check_stage_access,
        )
        self.resource_guard = resource_guard
        self._workflows: dict[str, PreparationCallbacks] = {}

    def configure_workflows(
        self,
        *,
        agent_chat: PreparationCallbacks,
        agent_preview: PreparationCallbacks,
        agent_invocation: PreparationCallbacks,
        work_turn: PreparationCallbacks,
    ) -> None:
        self._workflows = {
            'agent_chat': agent_chat,
            'agent_preview': agent_preview,
            'agent_invocation': agent_invocation,
            'work_turn': work_turn,
        }

    async def binding_for(
        self, session: AsyncSession, owner: Principal, model_id: UUID, base_ids: list[UUID]
    ) -> ModelBinding:
        owner = await self.knowledge.identity.principal_for_user(session, owner.id)
        bases = await self.store.snapshot(session, owner, base_ids)
        bindings = await self.models.bindings.resolve_many(
            session, sorted({model_id, *(base.binding.model_id for base in bases)})
        )
        for base in bases:
            if binding_fingerprint(bindings[base.binding.model_id]) != base.spec.fingerprint:
                raise AppError('knowledge_reindex_required', 'Embedding绑定已变化，请显式重建索引', 409)
        return bindings[model_id]

    async def can_use(self, session: AsyncSession, owner_id: UUID, base_ids: list[UUID]) -> bool:
        try:
            owner = await self.knowledge.identity.principal_for_user(session, owner_id)
            bases = await self.store.snapshot(session, owner, base_ids)
            for base in bases:
                current = await self.models.bindings.resolve(session, base.binding.model_id, lock=False)
                if binding_fingerprint(current) != base.spec.fingerprint:
                    return False
        except AppError:
            return False
        return True

    async def assert_plaza_sources(
        self, session: AsyncSession, owner: Principal, base_ids: list[UUID], *, lock: bool = False
    ) -> None:
        for base_id in sorted(base_ids):
            base = await self.knowledge.require(session, owner, base_id, manage=True, lock=lock)
            if base.owner_id != owner.id or base.document_policy != 'library':
                raise AppError('assistant_plaza_knowledge_owner', '只能授权本人拥有的已迁移知识库', 422)

    async def assistant_sources(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: UUID,
        version: int,
        base_ids: list[UUID],
        *,
        lock: bool = False,
        display: bool = False,
    ) -> Principal:
        require_capability(principal, 'agents', 'use')
        owner_id = await AssistantConversations().plaza_knowledge_owner(
            session, principal, conversation_id, version, base_ids, lock=lock, display=display
        )
        owner = (await self.knowledge.identity.principal_for_user(session, owner_id)).personal()
        require_capability(owner, 'knowledge', 'query')
        await self.assert_plaza_sources(session, owner, base_ids, lock=lock)
        return owner

    async def start(
        self,
        session: AsyncSession,
        *,
        principal: Principal,
        body: PreparationStart,
        identity: DeveloperIdentity | None = None,
    ) -> PreparationInfo:
        await lock_billing_admission(session)
        plaza_version = body.dependencies.get('plaza_version') if body.resource_type == 'agent_chat' else None
        if identity is None:
            require_execution_capabilities(
                principal,
                body.resource_type,
                knowledge=plaza_version is None,
                skills=bool(body.request.get('skill_slugs')),
            )
        if identity:
            if body.owner_id != identity.owner_id or principal.id != identity.owner_id:
                raise AppError('invalid_api_origin', 'Key preparation must use its current owner', 403)
            await self._authorize_key(session, identity, body.resource_type, body.resource_id, lock=True)
        owner_id, resource_type, resource_id = body.owner_id, body.resource_type, body.resource_id
        request_id, value, request = body.request_id, body.value, body.request
        base_ids, dependencies, namespace_id = body.base_ids, body.dependencies, body.namespace_id
        namespace = namespace_id or principal.id
        query = str(request.get('query', ''))
        if not 1 <= len(query) <= MAX_QUERY_CHARACTERS or '\x00' in query:
            raise AppError('invalid_knowledge_query', '知识检索问题须为1到8000字符', 422)
        await self.runs.lock_request(session, namespace, request_id)
        existing = await self.store.existing(session, namespace, request_id, value)
        if existing:
            return self.store.info(existing)
        owner = await self.knowledge.identity.principal_for_user(session, owner_id)
        if type(plaza_version) is int and identity is None and principal.id == owner_id:
            owner = await self.assistant_sources(session, principal, resource_id, plaza_version, base_ids)
        else:
            require_capability(owner, 'knowledge', 'query')
        bases = await self.store.snapshot(session, owner, base_ids)
        bindings = await self.models.bindings.resolve_many(session, sorted({base.binding.model_id for base in bases}))
        for base in bases:
            current = bindings[base.binding.model_id]
            if binding_fingerprint(current) != base.spec.fingerprint:
                raise AppError('knowledge_reindex_required', 'Embedding绑定已变化，请显式重建索引', 409)
        rerank = await self.knowledge.retrieval_rerank_binding(session, base_ids)
        row = await self.store.create(
            session,
            body=RetrievalAdmission(
                namespace_id=namespace,
                request_id=request_id,
                actor_id=principal.id,
                owner_id=owner_id,
                resource_type=resource_type,
                resource_id=resource_id,
                value=value,
                request=request,
                dependencies={
                    **dependencies,
                    'bases': [base.model_dump(mode='json') for base in bases],
                    'rerank_binding': rerank.model_dump(mode='json'),
                    'rerank_timeout_seconds': self.rerank_timeout_seconds,
                    'embedding_timeout_seconds': self.embedding_timeout_seconds,
                },
                key_id=identity.key_id if identity else None,
                application_id=identity.application_id if identity else None,
                timeout_seconds=self.query_timeout_seconds,
            ),
        )
        return self.store.info(row)

    async def require_run_bases(self, session: AsyncSession, run_id: UUID, resource_id: UUID) -> None:
        """A queued main generation still requires current library access after retrieval admission."""
        state = await self.store.state_for_run(session, run_id, resource_id)
        if state is None:
            return
        owner = await self.knowledge.identity.principal_for_user(session, state.owner_id)
        require_capability(owner, 'knowledge', 'query')
        for base in self.store.bases(state):
            await self.knowledge.authorize_base(session, owner, base.base_id, lock=True)

    async def check(self, session: AsyncSession, prepared: PreparedKnowledge, owner: Principal) -> None:
        row = await self.store.get(session, prepared.intent_id)
        if row.status != 'ready' or self.store.state(row).deadline_seconds <= 0:
            raise AppError('preparation_expired', '知识准备已失效', 409)
        await self.store.revalidate(session, owner, prepared.bases, hits=prepared.hits, lock=True)

    async def bind(self, session: AsyncSession, prepared: PreparedKnowledge, owner: Principal, run_id: UUID) -> None:
        for base in prepared.bases:
            sources = tuple(
                source.source
                for source in base.sources
                if any(hit.document_id == source.document_id for hit in prepared.hits)
            )
            await self.knowledge.files.references.bind_sources(
                session, owner, sources, resource_type='knowledge_run', resource_id=run_id
            )

    async def finalize(self, intent_id: UUID, token: UUID) -> None:
        async with self.database.sessions.begin() as session:
            await lock_billing_admission(session)
            row = await self.store.get(session, intent_id)
            state = self.store.state(row)
            if row.status != 'ready':
                return
            try:
                async with session.begin_nested():
                    if state.key_id is None:
                        await self.lock_main_request(session, state)
                    await self.authorize(session, state, lock=True)
                    await self.live_bindings(session, state)
                    if state.key_id is not None:
                        await self.lock_main_request(session, state)
                    bases = self.store.bases(state)
                    if not bases and row.hits:
                        raise AppError('knowledge_preparation_stale', '检索资料依赖已变化，请重新发起检索', 409)
                    main_binding = ModelRequest.model_validate(state.dependencies['main_request']).binding
                    bindings = await self.models.bindings.resolve_many(
                        session, sorted({main_binding.model_id, *(base.binding.model_id for base in bases)})
                    )
                    if bindings[main_binding.model_id] != main_binding or any(
                        binding_fingerprint(bindings[base.binding.model_id]) != base.spec.fingerprint for base in bases
                    ):
                        raise AppError('knowledge_preparation_stale', '模型依赖已变化', 409)
                    prepared = PreparedKnowledge(
                        intent_id=state.id, bases=bases, hits=[Hit.model_validate(hit) for hit in row.hits]
                    )
                    run = await self._workflows[state.resource_type].finalize(session, state, prepared)
                    await self.store.admitted(session, state.id, run.id, token)
            except AppError as error:
                row = await self.store.get(session, intent_id, lock=True)
                if row.tick_token == token:
                    await self.store.fail(
                        session, row, 'failed', error.code, error.message, retry_after=error.retry_after
                    )
                    callbacks = self._workflows.get(state.resource_type)
                    if callbacks is not None and callbacks.on_terminal is not None:
                        await callbacks.on_terminal(session, state)

    async def lock_main_request(self, session: AsyncSession, state: RetrievalState) -> None:
        if state.resource_type == 'work_turn':
            request_id = uuid5(state.resource_id, str(state.request['body']['client_request_id']))
            await self.runs.lock_request(session, state.owner_id, request_id)
        elif state.resource_type == 'chat':
            request_id = UUID(state.request['client_request_id'])
        else:
            request_id = UUID(state.request['runtime_request_id'])
        await self.runs.lock_request(session, state.actor_id, request_id)

    async def query(
        self,
        session: AsyncSession,
        principal: Principal,
        base_id: UUID,
        body: QueryRequest,
        *,
        identity: DeveloperIdentity | None = None,
        namespace_id: UUID | None = None,
    ) -> PreparationInfo:
        await lock_billing_admission(session)
        value = fingerprint(['knowledge_query', str(base_id), body.model_dump(mode='json')])
        namespace = namespace_id or principal.id
        await self.runs.lock_request(session, namespace, body.client_request_id)
        await self.knowledge.authorize_base(session, principal, base_id)
        row = await self.store.existing(session, namespace, body.client_request_id, value)
        if row is not None:
            return self.store.info(row) if identity else await self.info(session, principal, row.id)
        return await self.start(
            session,
            principal=principal,
            identity=identity,
            body=PreparationStart(
                owner_id=principal.id,
                resource_type='knowledge_query',
                resource_id=base_id,
                request_id=body.client_request_id,
                value=value,
                request=body.model_dump(mode='json'),
                base_ids=[base_id],
                dependencies={},
                namespace_id=namespace,
            ),
        )

    async def admission_rate(
        self, session: AsyncSession, model_id: UUID, identity: DeveloperIdentity, tokens: int = 1
    ) -> None:
        await self.usage.preflight(
            session,
            self.models,
            user_id=identity.owner_id,
            key_id=identity.key_id,
            model_id=model_id,
            input_tokens=tokens,
        )

    async def _authorize_key(
        self,
        session: AsyncSession,
        identity: DeveloperIdentity,
        resource_type: str,
        resource_id: UUID,
        *,
        lock: bool,
    ) -> None:
        if resource_type == 'agent_invocation':
            await self.keys.authorize_agent(session, identity, resource_id, lock=lock)
        elif resource_type == 'knowledge_query':
            await self.keys.authorize_identity(session, identity, [], scope='knowledge:query', lock=lock)
        else:
            raise AppError('invalid_api_origin', 'Unsupported Key preparation origin', 403)

    async def authorize(self, session: AsyncSession, state: RetrievalState, *, lock: bool = False) -> Principal:
        principal = await self.knowledge.identity.principal_for_user(session, state.owner_id)
        plaza_version = state.dependencies.get('plaza_version') if state.resource_type == 'agent_chat' else None
        if state.key_id is None:
            require_execution_capabilities(
                principal,
                state.resource_type,
                knowledge=plaza_version is None,
                skills=bool(state.request.get('skill_slugs')),
            )
        if state.key_id is not None:
            assert state.application_id is not None
            identity = DeveloperIdentity(state.application_id, state.key_id, state.owner_id)
            await self._authorize_key(session, identity, state.resource_type, state.resource_id, lock=lock)
        if self.resource_guard is not None:
            await self.resource_guard(session, state)
        if type(plaza_version) is int and state.key_id is None and state.actor_id == state.owner_id:
            return await self.assistant_sources(
                session,
                principal,
                state.resource_id,
                plaza_version,
                [base.base_id for base in self.store.bases(state)],
                lock=lock,
            )
        if state.key_id is not None and state.resource_type == 'knowledge_query':
            principal = principal.personal()
        if state.resource_type in {'agent_preview', 'agent_invocation'}:
            application_id = state.dependencies.get('config', {}).get('application_id')
            if application_id:
                if state.key_id:
                    await self.applications.require_active_owned(
                        session, state.owner_id, UUID(application_id), lock=lock
                    )
                else:
                    await self.applications.require_owned(session, state.owner_id, UUID(application_id), lock=lock)
        return principal

    async def live_bindings(self, session: AsyncSession, state: RetrievalState) -> None:
        bases = self.store.bases(state)
        main = (
            ModelRequest.model_validate(state.dependencies['main_request']).binding
            if 'main_request' in state.dependencies
            else None
        )
        model_ids = {base.binding.model_id for base in bases}
        rerank = rerank_binding(state)
        if rerank is None and bases:
            raise AppError('knowledge_rerank_required', '检索缺少重排模型，请配置后重新发起检索', 409)
        if rerank is not None:
            model_ids.add(rerank.model_id)
        if main:
            model_ids.add(main.model_id)
        bindings = await self.models.bindings.resolve_many(session, sorted(model_ids))
        if rerank is not None and bindings[rerank.model_id] != rerank:
            raise AppError('knowledge_preparation_stale', '重排模型依赖已变化', 409)
        if main and bindings[main.model_id] != main:
            raise AppError('knowledge_preparation_stale', '主模型依赖已变化', 409)
        for base in bases:
            if binding_fingerprint(bindings[base.binding.model_id]) != base.spec.fingerprint:
                raise AppError('knowledge_reindex_required', 'Embedding绑定已变化，请显式重建', 409)

    async def check_dependencies(self, session: AsyncSession, state: RetrievalState) -> None:
        callbacks = self._workflows.get(state.resource_type)
        if callbacks is not None:
            await callbacks.check_dependencies(session, state)

    async def check_stage_access(
        self, session: AsyncSession, state: RetrievalState, *, lock: bool = False
    ) -> Principal:
        principal = await self.authorize(session, state, lock=lock)
        await self.live_bindings(session, state)
        await self.check_dependencies(session, state)
        return principal

    async def tick(self, intent_id: UUID) -> None:
        async with self.database.sessions.begin() as session:
            claimed = await self.store.claim(session, intent_id)
        if claimed is None:
            await self.cancel_children_if_terminal(intent_id)
            return
        state, token = claimed
        execution = asyncio.create_task(self._stage(state, token))
        deadline = asyncio.create_task(self._deadline(state, token))
        control = asyncio.create_task(self._observe(state.id, token))
        try:
            done, _ = await asyncio.wait({execution, deadline, control}, return_when=asyncio.FIRST_COMPLETED)
            if control in done and execution not in done:
                await control
                execution.cancel()
                await asyncio.gather(execution, return_exceptions=True)
                await self.cancel_children_if_terminal(intent_id)
                return
            if deadline in done:
                await deadline
                execution.cancel()
                await asyncio.gather(execution, return_exceptions=True)
                await self.cancel_children_if_terminal(intent_id)
                return
            await execution
        except asyncio.CancelledError:
            execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)
            async with self.database.sessions.begin() as session:
                row = await self.store.get(session, intent_id, lock=True)
                if row.tick_token == token:
                    await self.store.fail(session, row, 'interrupted', 'worker_stopped', '知识准备执行进程停止')
            await self.cancel_children_if_terminal(intent_id)
            raise
        except Exception as error:
            code, message = (
                (error.code, error.message)
                if isinstance(error, AppError)
                else (
                    ('knowledge_timeout', '知识检索已达到本轮时限，请查看检索记录后重试')
                    if isinstance(error, TimeoutError)
                    else ('knowledge_unavailable', '知识检索未完成')
                )
            )
            async with self.database.sessions.begin() as session:
                row = await self.store.get(session, intent_id, lock=True)
                if row.tick_token == token:
                    await self.store.fail(
                        session,
                        row,
                        'failed',
                        code,
                        message,
                        retry_after=error.retry_after if isinstance(error, AppError) else None,
                    )
            await self.cancel_children_if_terminal(intent_id)
        finally:
            deadline.cancel()
            control.cancel()
            await asyncio.gather(deadline, control, return_exceptions=True)

    async def _observe(self, intent_id: UUID, token: UUID) -> None:
        while True:
            await asyncio.sleep(0.2)
            async with self.database.sessions.begin() as session:
                state = await self.store.control(session, intent_id, token)
            if state != 'active':
                return

    async def _deadline(self, state: RetrievalState, token: UUID) -> None:
        await asyncio.sleep(max(0.001, state.deadline_seconds))
        async with self.database.sessions.begin() as session:
            row = await self.store.get(session, state.id, lock=True)
            if row.tick_token == token:
                await self.store.fail(
                    session, row, 'failed', 'knowledge_timeout', '知识检索已达到本轮时限，请查看检索记录后重试'
                )

    async def _stage(self, state: RetrievalState, token: UUID) -> None:
        if state.status == 'ready':
            await self.finalize(state.id, token)
            return
        completed = await self.execution.advance(state, token, self.vectors)
        if completed and state.resource_type != 'knowledge_query':
            await self.finalize(state.id, token)

    async def rerank_candidates_for_run(self, session: AsyncSession, state: RetrievalState, run_id: UUID) -> list[Hit]:
        vector_hits = [Hit.model_validate(hit) for hit in state.dependencies.get('retrieval_candidates', [])]
        graph_hits = [Hit.model_validate(hit) for hit in state.dependencies.get('retrieval_graph_candidates', [])]
        candidates, _ = RetrievalExecution._merge_candidates(vector_hits, graph_hits)
        for index, batch in enumerate(rerank_batches(state, candidates)):
            key = 'query_rerank' if index == 0 else f'query_rerank:{index}'
            if await self.steps.step(session, state.id, key) == run_id:
                return batch
        raise AppError('knowledge_preparation_stale', '重排运行不属于冻结批次', 409)

    async def info(self, session: AsyncSession, principal: Principal, intent_id: UUID) -> PreparationInfo:
        row = await self.store.get(session, intent_id)
        if row.key_id is not None or not self.can_observe(self.store.state(row), principal):
            raise AppError('preparation_not_found', '知识准备不存在', 404)
        state = self.store.state(row)
        require_capability(
            principal,
            {'chat': 'chat', 'agent_chat': 'agents', 'agent_preview': 'agents', 'work_turn': 'work'}.get(
                state.resource_type, 'knowledge'
            ),
        )
        if row.resource_type == 'knowledge_query':
            await self.knowledge.authorize_base(session, principal, row.resource_id)
        if row.hits and row.main_run_id is None:
            owner = await self.authorize(session, state)
            # Reading a completed result must still enforce current source ACL.
            for hit in row.hits:
                await self.knowledge.authorize_base(session, owner, UUID(str(hit['knowledge_base_id'])))
                await self.knowledge.materials.document_info(
                    session, UUID(str(hit['knowledge_base_id'])), UUID(str(hit['document_id']))
                )
                await self.knowledge.materials.require_document_source(
                    session, owner, UUID(str(hit['knowledge_base_id'])), UUID(str(hit['document_id']))
                )
        run = await self.runs.projection(session, row.main_run_id) if row.main_run_id else None
        require_preview_script_access(principal, run)
        result = self.store.info(row, run)
        if state.resource_type == 'agent_chat' and state.dependencies.get('plaza_version') is not None:
            result.hits = []
            result.diagnostics = {}
            return result
        for base in self.store.bases(state):
            current = await self.knowledge.require(session, principal, base.base_id)
            if not self.knowledge.manages(principal, current):
                result.diagnostics = {}
                break
        if row.main_run_id:
            result.hits = await self.owner_visible_hits(session, row.owner_id, result.hits)
        return result

    @staticmethod
    def can_observe(state: RetrievalState, principal: Principal) -> bool:
        if state.resource_type == 'chat':
            return state.owner_id == principal.id
        if state.resource_type == 'knowledge_query':
            # Access to a base does not transfer another actor's query or its frozen hits.
            # Apply the same ownership boundary to polling and cancellation, including admins.
            return state.actor_id == principal.id
        if state.resource_type == 'work_turn':
            return state.owner_id == principal.id
        return state.owner_id == state.actor_id == principal.id

    async def owner_visible_hits(self, session: AsyncSession, owner_id: UUID, hits: list[Hit]) -> list[Hit]:
        if not await self.knowledge.identity.is_active(session, owner_id):
            return []
        owner = await self.knowledge.identity.principal_for_user(session, owner_id)
        return await self.visible_hits(session, owner, hits)

    async def visible_hits(self, session: AsyncSession, principal: Principal, hits: list[Hit]) -> list[Hit]:
        visible = []
        for hit in hits:
            try:
                await self.knowledge.authorize_base(session, principal, hit.knowledge_base_id)
                await self.knowledge.materials.document_info(session, hit.knowledge_base_id, hit.document_id)
                await self.knowledge.materials.require_document_source(
                    session, principal, hit.knowledge_base_id, hit.document_id
                )
            except AppError:
                continue
            visible.append(hit)
        return visible

    async def public_info(
        self, session: AsyncSession, identity: DeveloperIdentity, agent_id: UUID, intent_id: UUID
    ) -> PreparationInfo:
        row = await self.store.get(session, intent_id)
        if (
            row.key_id != identity.key_id
            or row.application_id != identity.application_id
            or row.resource_id != agent_id
        ):
            raise AppError('preparation_not_found', 'Preparation is unavailable', 404)
        if conversation_id := row.dependencies.get('api_conversation_id'):
            await AssistantConversations().authorize(
                session, Principal(identity.owner_id, '', False), UUID(str(conversation_id)), api=True
            )
        if row.main_run_id is None:
            await self.authorize(session, self.store.state(row))
        else:
            await self.authorize_public_run(session, identity, agent_id, row.main_run_id)
        run = await self.runs.projection(session, row.main_run_id) if row.main_run_id else None
        return self.store.info(row, run, include_details=False)

    async def authorize_public_run(
        self, session: AsyncSession, identity: DeveloperIdentity, agent_id: UUID, run_id: UUID
    ) -> UUID:
        await self.runs.resource_snapshot(session, run_id, 'agent_invocation', agent_id)
        return await self.keys.authorize_run(
            session, run_id, scope='agents:invoke', agent_id=agent_id, expected_identity=identity
        )

    async def cancel(self, session: AsyncSession, principal: Principal, intent_id: UUID) -> PreparationInfo:
        row = await self.store.get(session, intent_id, lock=True)
        if row.key_id is not None or not self.can_observe(self.store.state(row), principal):
            raise AppError('preparation_not_found', '知识准备不存在', 404)
        require_capability(
            principal,
            {'chat': 'chat', 'agent_chat': 'agents', 'agent_preview': 'agents', 'work_turn': 'work'}.get(
                row.resource_type, 'knowledge'
            ),
        )
        jobs = row.dependencies.get('retrieval_graph_jobs')
        await self._cancel_graph_jobs(self.store.state(row), jobs)
        result = await self._cancel_authorized(session, intent_id, '知识准备已取消')
        require_preview_script_access(principal, result.run)
        result.hits = await self.owner_visible_hits(session, row.owner_id, result.hits)
        return result

    async def cancel_public(
        self, session: AsyncSession, identity: DeveloperIdentity, agent_id: UUID, intent_id: UUID
    ) -> PreparationInfo:
        row = await self.store.get(session, intent_id, lock=True)
        if (
            row.key_id != identity.key_id
            or row.application_id != identity.application_id
            or row.resource_id != agent_id
        ):
            raise AppError('preparation_not_found', 'Preparation is unavailable', 404)
        await self.public_info(session, identity, agent_id, intent_id)
        await self._cancel_graph_jobs(self.store.state(row), row.dependencies.get('retrieval_graph_jobs'))
        return await self._cancel_authorized(
            session, intent_id, 'Knowledge preparation cancelled', include_details=False
        )

    async def _cancel_authorized(
        self, session: AsyncSession, intent_id: UUID, message: str, *, include_details: bool = True
    ) -> PreparationInfo:
        row = await self.store.get(session, intent_id)
        if row.main_run_id:
            return await self.cancel_main(session, intent_id, include_details=include_details)
        await self.store.fail(session, row, 'cancelled', 'knowledge_cancelled', message)
        row = await self.store.get(session, intent_id)
        return self.store.info(row, include_details=include_details)

    async def cancel_main(
        self, session: AsyncSession, intent_id: UUID, *, include_details: bool = True
    ) -> PreparationInfo:
        row = await self.store.get(session, intent_id)
        assert row.main_run_id is not None
        snapshot, release = await self.runs.resource_cancel(
            session, row.main_run_id, row.resource_type, row.resource_id
        )
        if release:
            await self.usage.settle(session, row.main_run_id, rejected_before_execution=True)
        await RunLifecycle(ChatService()).project(session, snapshot)
        result = self.store.info(row, snapshot, include_details=include_details)
        if result.hits:
            result.hits = await self.owner_visible_hits(session, row.owner_id, result.hits)
        return result

    async def _cancel_graph_jobs(self, state: RetrievalState, jobs: object) -> None:
        graph = self.execution.graph
        if graph is None or not isinstance(jobs, dict) or not jobs:
            return
        try:
            async with self.database.sessions() as session:
                try:
                    principal = await self.authorize(session, state)
                except AppError:
                    principal = await self.knowledge.identity.principal_for_user(session, state.owner_id)
            await graph.cancel(principal, jobs)
        except AppError:
            return

    async def cancel_children_if_terminal(self, intent_id: UUID) -> None:
        async with self.database.sessions() as session:
            row = await self.store.get(session, intent_id)
            if row.status not in {'failed', 'cancelled', 'interrupted'}:
                return
            steps = await self.steps.children(session, intent_id)
            owner_id = row.owner_id
            state = self.store.state(row)
            jobs = row.dependencies.get('retrieval_graph_jobs')
        await self._cancel_graph_jobs(state, jobs)
        for child_id in steps:
            async with self.database.sessions.begin() as session:
                _, release = await self.runs.cancel(session, child_id, owner_id)
                if release:
                    await self.usage.settle(session, child_id, rejected_before_execution=True)
        callbacks = self._workflows.get(row.resource_type)
        if callbacks is not None and callbacks.on_terminal is not None:
            async with self.database.sessions.begin() as session:
                await callbacks.on_terminal(session, self.store.state(row))