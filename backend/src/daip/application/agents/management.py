from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from daip.application.execution.references import RunReferences
from daip.modules.agents.public import (
    AgentConfig,
    AgentInfo,
    AgentService,
    AgentSummary,
    AgentUpdate,
    AssistantConversations,
    PlazaApplicationInfo,
    PlazaConfig,
    PlazaDecision,
    PlazaPublishRequest,
)
from daip.modules.developer.public import ApplicationService
from daip.modules.files.public import FileService
from daip.modules.knowledge.public import KnowledgeService, RerankPolicy
from daip.modules.models.public import ModelBinding, ModelService
from daip.modules.skills.public import SkillService, resolve_selection
from daip.modules.work.public import WorkService
from daip.runtime.runs import RunStore
from daip.shared.errors import AppError
from daip.shared.platform_permissions import require_capability
from daip.shared.principal import Principal
from daip.shared.references import reference_conflict

if TYPE_CHECKING:
    from daip.application.knowledge.preparation import KnowledgePreparation


def owner(agent: AgentInfo) -> Principal:
    return Principal(agent.owner_id, '', False)


class AgentManagementService:
    def __init__(
        self,
        agents: AgentService,
        applications: ApplicationService,
        models: ModelService,
        work: WorkService | None = None,
        runs: RunReferences | None = None,
        knowledge_resources: KnowledgeService | None = None,
        files: FileService | None = None,
    ) -> None:
        self._agents, self._applications, self._models = agents, applications, models
        self._work, self._runs, self._knowledge_resources = (
            work or WorkService(),
            runs or RunReferences(RunStore()),
            knowledge_resources,
        )
        self.files = files
        self.knowledge: KnowledgePreparation | None = None

    async def knowledge_policy(self, session: AsyncSession, principal: Principal, base_ids: list[UUID]) -> RerankPolicy:
        require_capability(principal, 'knowledge', 'read')
        assert self.knowledge is not None
        for base_id in sorted(base_ids):
            await self.knowledge.knowledge.authorize_base(session, principal, base_id)
        return await self.knowledge.knowledge.retrieval_rerank_policy(session, base_ids)

    async def remove(self, session: AsyncSession, principal: Principal, agent_id: UUID) -> AgentInfo:
        retired_conversations: list[UUID] = []

        async def referenced(current: AsyncSession, target: UUID) -> bool:
            references = await self._work.agent_references(current, target)
            references.extend(await self._runs.agent_references(current, target))
            conversation_ids = await AssistantConversations().conversation_ids(current, target)
            retired_conversations.extend(
                await AssistantConversations().conversation_ids(current, target, personal_only=True)
            )
            references.extend(await self._runs.assistant_references(current, target, conversation_ids))
            if self._knowledge_resources is not None:
                references.extend(await self._knowledge_resources.references.agent_references(current, target))
            if references:
                raise reference_conflict(
                    'agent_referenced', '智能体仍被当前任务使用，请先解除引用', principal, references
                )
            return False

        result = await self._agents.remove(session, principal, agent_id, reference_check=referenced)
        if self.files is not None:
            await self.files.references.release_resources(
                session, resource_type='agent_chat', resource_ids=tuple(retired_conversations), actor_id=principal.id
            )
        return result

    async def validate(
        self, session: AsyncSession, principal: Principal, config: AgentConfig, *, publish: bool = False
    ) -> ModelBinding:
        # All binding writers use application -> model -> connection -> agent -> skills.
        if config.application_id is not None:
            if publish:
                await self._applications.require_active_owned(session, principal.id, config.application_id)
            else:
                await self._applications.require_owned(session, principal.id, config.application_id)
        binding = (
            await self.knowledge.binding_for(session, principal, config.model_id, config.knowledge_base_ids)
            if config.knowledge_base_ids and self.knowledge
            else await self._models.bindings.resolve(session, config.model_id)
        )
        if binding.model_type != 'chat':
            raise AppError('model_unavailable', '智能体仅支持聊天模型', 422)
        if config.max_tokens > binding.max_output_tokens:
            raise AppError('agent_token_limit', '输出长度超过所选模型限制', 422)
        if config.knowledge_base_ids and self.knowledge:
            await self.knowledge.knowledge.retrieval_rerank_binding(session, config.knowledge_base_ids)
        return binding

    async def create(
        self, session: AsyncSession, principal: Principal, config: AgentConfig, client_request_id: UUID | None = None
    ) -> AgentInfo:
        if client_request_id is not None:
            existing = await self._agents.existing_create(session, principal, client_request_id, config)
            if existing is not None:
                return existing
        await self.validate(session, Principal(principal.id, '', False), config)
        await resolve_selection(session, principal.id, config.skill_slugs)
        return await self._agents.create(session, principal, config, client_request_id=client_request_id)

    async def update(self, session: AsyncSession, principal: Principal, agent_id: UUID, body: AgentUpdate) -> AgentInfo:
        agent = await self._agents.get(session, principal, agent_id, expected_version=body.expected_version)
        config = AgentConfig.model_validate(body.model_dump(exclude={'expected_version'}))
        await self.validate(session, owner(agent), config, publish=agent.enabled)
        await self._agents.get(session, principal, agent_id, lock=True, expected_version=body.expected_version)
        await resolve_selection(session, agent.owner_id, config.skill_slugs)
        return await self._agents.update(session, principal, agent_id, config, body.expected_version)

    async def enable(
        self, session: AsyncSession, principal: Principal, agent_id: UUID, expected_version: int
    ) -> AgentInfo:
        agent = await self._agents.get(session, principal, agent_id, expected_version=expected_version)
        config = AgentConfig.model_validate(agent.model_dump(include=set(AgentConfig.model_fields)))
        await self.validate(session, owner(agent), config, publish=True)
        await self._agents.get(session, principal, agent_id, lock=True, expected_version=expected_version)
        await resolve_selection(session, agent.owner_id, config.skill_slugs)
        return await self._agents.set_enabled(session, principal, agent_id, expected_version, True)

    async def available(self, session: AsyncSession, principal: Principal) -> list[AgentSummary]:
        # A directory is a read: do not accumulate row locks across unrelated owners/models.
        models = {row.id: row for row in await self._models.catalog.list(session) if row.model_type == 'chat'}
        result = []
        for summary in await self._agents.summaries(session, principal):
            agent = await self._agents.get(session, principal, summary.id)
            config = agent.configuration
            skills = {row.slug for row in await SkillService().available(session, agent.owner_id)}
            if (
                config.model_id not in models
                or config.max_tokens > models[config.model_id].max_output_tokens
                or not set(config.skill_slugs) <= skills
                or config.application_id is None
            ):
                continue
            try:
                if (
                    config.knowledge_base_ids
                    and self.knowledge
                    and not await self.knowledge.can_use(session, agent.owner_id, config.knowledge_base_ids)
                ):
                    continue
                await self._applications.require_active_owned(
                    session, agent.owner_id, config.application_id, lock=False
                )
            except AppError:
                continue
            result.append(summary)
        return result

    async def publish_plaza(
        self, session: AsyncSession, principal: Principal, agent_id: UUID, request: PlazaPublishRequest
    ) -> PlazaApplicationInfo:
        principal.require_permission('platform:agents:plaza_publish')
        agent = await self._agents.get(session, principal, agent_id, expected_version=request.expected_version)
        if not agent.enabled:
            raise AppError('assistant_disabled', '请先启用助手，再上架广场', 409)
        published = PlazaConfig(
            **agent.configuration.model_dump(),
            department_id=request.department_id,
            allow_knowledge=request.allow_knowledge,
            allow_source_display=request.allow_source_display,
        )
        await self._validate_plaza(session, principal, published)
        return await self._agents.apply_plaza(
            session, principal, agent_id, request.expected_version, published, request.reason.strip()
        )

    async def review_plaza(
        self, session: AsyncSession, principal: Principal, application_id: UUID, decision: PlazaDecision
    ) -> PlazaApplicationInfo:
        application = await self._agents.plaza_application(session, principal, application_id)
        if application.status != 'pending':
            raise AppError('plaza_application_closed', '该申请已经处理', 409)
        config = None
        if decision.approve:
            assert self.knowledge is not None
            applicant = await self.knowledge.knowledge.identity.principal_for_user(session, application.owner_id)
            applicant.require_permission('platform:agents:plaza_publish')
            config = application.config.model_copy(update={'department_id': decision.department_id})
            await self._validate_plaza(session, applicant, config)
        return await self._agents.finish_plaza_application(
            session,
            principal,
            application_id,
            status='approved' if decision.approve else 'rejected',
            note=decision.note.strip(),
            config=config,
        )

    async def _validate_plaza(self, session: AsyncSession, principal: Principal, config: PlazaConfig) -> None:
        if config.allow_source_display and not (config.allow_knowledge and config.knowledge_base_ids):
            raise AppError('assistant_plaza_sources_require_knowledge', '展示来源需要授权检索绑定的知识库', 422)
        if config.skill_slugs:
            require_capability(principal, 'skills', 'use')
            await resolve_selection(session, principal.id, config.skill_slugs)
        if config.knowledge_base_ids:
            if not config.allow_knowledge:
                raise AppError('assistant_plaza_knowledge_consent', '请确认允许使用者通过此助手检索绑定资料', 422)
            require_capability(principal, 'knowledge', 'query')
            assert self.knowledge is not None
            await self.knowledge.assert_plaza_sources(session, principal.personal(), config.knowledge_base_ids)
        if config.department_id is not None:
            assert self.knowledge is not None
            departments = await self.knowledge.knowledge.identity.active_departments(session)
            if not any(identifier == config.department_id for identifier, _ in departments):
                raise AppError('assistant_plaza_department', '请选择有效的部门', 422)
        await self.validate(session, principal.personal(), config)
