"""Interpret business references and console links above the opaque Run store."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from daip.runtime.contracts import ActiveRunReference
from daip.runtime.runs import RunStore
from daip.shared.references import ResourceReference


class RunReferences:
    def __init__(self, runs: RunStore) -> None:
        self.runs = runs

    async def connection_references(self, session: AsyncSession, connection_id: UUID) -> list[ResourceReference]:
        rows = await self.runs.active_references(
            session, payload_path=('binding', 'connection_id'), payload_value=str(connection_id)
        )
        return [self.project(row) for row in rows]

    async def references_connection(self, session: AsyncSession, connection_id: UUID) -> bool:
        return bool(await self.connection_references(session, connection_id))

    async def model_references(self, session: AsyncSession, model_id: UUID) -> list[ResourceReference]:
        rows = await self.runs.active_references(
            session, payload_path=('binding', 'model_id'), payload_value=str(model_id)
        )
        return [self.project(row) for row in rows]

    async def agent_references(self, session: AsyncSession, agent_id: UUID) -> list[ResourceReference]:
        rows = await self.runs.active_references(
            session, resource_types=('agent_preview', 'agent_invocation'), resource_id=agent_id
        )
        return [self.project(row) for row in rows]

    async def assistant_references(
        self, session: AsyncSession, agent_id: UUID, conversation_ids: list[UUID]
    ) -> list[ResourceReference]:
        rows = await self.runs.active_references(session, resource_types=('agent_chat',))
        allowed = set(conversation_ids)
        return [
            ResourceReference(
                'run',
                row.id,
                '进行中的助手对话',
                row.status,
                row.owner_id,
                f'/agents/{agent_id}/chat?conversation={row.resource_id}',
            )
            for row in rows
            if row.resource_id in allowed
        ]

    @staticmethod
    def project(row: ActiveRunReference) -> ResourceReference:
        path = None
        if row.resource_type in {'agent_preview', 'agent_invocation'}:
            path = f'/agents/{row.resource_id}'
        elif row.resource_type == 'work_turn':
            path = f'/work?taskId={row.resource_id}'
        elif row.resource_type == 'connection_test':
            path = '/models'
        return ResourceReference('run', row.id, '进行中的运行', row.status, row.owner_id, path)
