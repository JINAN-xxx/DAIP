"""Execution snapshots inherit their resource's personal content boundary."""

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from daip.modules.agents.public import AgentService, AssistantConversations
from daip.modules.work.public import WorkService
from daip.runtime.contracts import RunSnapshot
from daip.shared.errors import AppError
from daip.shared.platform_permissions import require_capability
from daip.shared.principal import Principal

if TYPE_CHECKING:
    from daip.application.knowledge.graph.runs import GraphRuns
    from daip.application.knowledge.preparation import KnowledgePreparation


def require_preview_script_access(principal: Principal, run: RunSnapshot | None) -> None:
    if run is not None and run.resource_type == 'agent_preview' and (run.result or {}).get('skill_execution'):
        require_capability(principal, 'agents', 'debug')
        require_capability(principal, 'agents', 'execute_skill')
        require_capability(principal, 'skills', 'use')


class RunContentAccess:
    def __init__(
        self, agents: AgentService, work: WorkService, graph: 'GraphRuns', knowledge: 'KnowledgePreparation'
    ) -> None:
        self.agents, self.work, self.graph, self.knowledge = agents, work, graph, knowledge

    async def require_personal(self, session: AsyncSession, principal: Principal, kind: str, resource_id: UUID) -> None:
        if kind in {'chat', 'chat_summary'}:
            require_capability(principal, 'chat')
        elif kind in {'agent_chat', 'agent_summary'}:
            require_capability(principal, 'agents', 'use')
        elif kind == 'agent_preview':
            require_capability(principal, 'agents', 'read')
        elif kind in {'work_turn', 'work_agent', 'work_agent_model'}:
            require_capability(principal, 'work', 'read')
        if kind in {'agent_preview', 'agent_invocation'}:
            await self.agents.get(session, principal, resource_id)
        elif kind == 'agent_chat':
            await AssistantConversations().authorize(session, principal, resource_id)
        elif kind == 'agent_summary':
            link = await self.agents.summary_for_parent(session, resource_id)
            if link is None or link.owner_id != principal.id:
                raise AppError('run_not_found', '运行不存在', 404)
            await AssistantConversations().authorize(session, principal, link.conversation_id)
        elif kind in {'work_turn', 'work_agent', 'work_agent_model'}:
            await self.work.require(session, principal, resource_id)

    async def authorize_read(self, session: AsyncSession, principal: Principal, value: RunSnapshot) -> None:
        await self.require_personal(session, principal, value.resource_type, value.resource_id)
        require_preview_script_access(principal, value)
        if value.resource_type in {'public', 'agent_invocation'}:
            require_capability(principal, 'developer', 'read')
        elif value.resource_type == 'connection_test':
            principal.require_permission('platform:models:test')
        elif value.resource_type in {'knowledge_embedding', 'knowledge_rerank'}:
            require_capability(principal, 'knowledge', 'read')
            state = await self.knowledge.store.find_state(session, value.resource_id)
            if state is not None:
                module = {'chat': 'chat', 'agent_chat': 'agents', 'agent_preview': 'agents', 'work_turn': 'work'}.get(
                    state.resource_type
                )
                if module is not None:
                    require_capability(principal, module, 'read')
                if state.key_id is not None:
                    require_capability(principal, 'developer', 'read')
        await self.graph.authorize_read(session, principal, value)
