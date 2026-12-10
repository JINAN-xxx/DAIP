"""Workspace task access and mode-specific operations."""

from typing import TYPE_CHECKING, Literal

from daip.shared.platform_permissions import require_capability

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from daip.application.work.agent import WorkAgentService
    from daip.application.work.runs import WorkRunService
    from daip.modules.work.public import TaskDetail, TaskPage, WorkService
    from daip.runtime.contracts import RunSnapshot
    from daip.shared.principal import Principal


class WorkTasks:
    def __init__(self, work: 'WorkService', agent: 'WorkAgentService', historical: 'WorkRunService') -> None:
        self.work = work
        self.agent = agent
        self.historical = historical

    async def list(
        self,
        session: 'AsyncSession',
        principal: 'Principal',
        *,
        page: int,
        page_size: int,
        search: str,
        status: Literal['active', 'completed', 'archived'] | None,
        include_archived: bool,
    ) -> 'TaskPage':
        result = await self.work.list_tasks(
            session,
            principal,
            page=page,
            page_size=page_size,
            search=search,
            status=status,
            include_archived=include_archived,
        )
        for item in result.items:
            if item.mode == 'legacy':
                item.preparation_id = await self.historical.preparation_id(session, item.id)
        return result

    async def detail(self, session: 'AsyncSession', principal: 'Principal', task_id: 'UUID') -> 'TaskDetail':
        task = await self.work.require(session, principal, task_id)
        if task.mode == 'legacy':
            return await self.historical.detail(session, principal, task_id)
        return await self.agent.detail(session, principal, task_id)

    async def cancel(
        self, session: 'AsyncSession', principal: 'Principal', task_id: 'UUID', run_id: 'UUID'
    ) -> 'RunSnapshot':
        async with session.begin():
            task = await self.work.require(session, principal, task_id)
            if task.mode == 'legacy':
                require_capability(principal, 'work', 'use')
                return await self.historical.cancel(session, principal, task_id, run_id)
            return await self.agent.cancel(session, principal, task_id, run_id)
