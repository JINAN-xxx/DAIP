"""Graph recall for durable retrieval: submit per base, poll, and degrade when unbuilt."""

from uuid import UUID

from daip.application.knowledge.graph.jobs import GraphJobs
from daip.infrastructure.database import Database
from daip.modules.knowledge.public import (
    GRAPH_TERMINAL,
    GraphJobInfo,
    GraphPort,
    GraphQueryRequest,
    GraphQueryResult,
    GraphService,
)
from daip.shared.errors import AppError
from daip.shared.principal import Principal

UNBUILT_GRAPH_ERRORS = frozenset(
    {
        'graph_unavailable',
        'graph_not_configured',
        'graph_not_ready',
        'graph_stale',
        'graph_source_stale',
        'graph_source_unparsed',
        'graph_source_invalid',
        'graph_empty',
        'graph_manifest_invalid',
        'graph_snapshot_corrupt',
        'graph_busy',
    }
)


class GraphRetrieval:
    def __init__(self, database: Database, jobs: GraphJobs, service: GraphService, sdk: GraphPort) -> None:
        self.database, self.jobs, self.service, self.sdk = database, jobs, service, sdk

    async def available(self) -> bool:
        return await self.sdk.available()

    async def ready(self, principal: Principal, base_ids: list[UUID]) -> bool:
        async with self.database.sessions() as session:
            for base_id in base_ids:
                if not await self.service.ready(session, principal, base_id):
                    return False
        return True

    async def submit(self, principal: Principal, base_id: UUID, body: GraphQueryRequest) -> GraphJobInfo | None:
        """Submit or replay the per-base query job; None means the graph cannot serve this request."""
        try:
            return await self.jobs.submit(principal, base_id, body, 'query')
        except AppError as error:
            if error.code in UNBUILT_GRAPH_ERRORS:
                return None
            raise

    async def status(self, principal: Principal, base_id: UUID, job_id: UUID) -> GraphJobInfo:
        async with self.database.sessions() as session:
            return await self.service.query_status(session, principal, base_id, job_id)

    async def cancel(self, principal: Principal, jobs: dict[str, str]) -> None:
        """Best-effort cancellation so degraded or cancelled retrievals never leave billing jobs behind."""

        async def cancel_one(base_id: str, job_id: str) -> None:
            try:
                async with self.database.sessions.begin() as session:
                    await self.service.cancel(session, principal, UUID(base_id), UUID(job_id))
            except AppError:
                return

        for base_id, job_id in jobs.items():
            await cancel_one(base_id, job_id)

    @staticmethod
    def result(job: GraphJobInfo) -> GraphQueryResult | None:
        """Return the finished graph result, None while running, and fail loudly when terminal."""
        if isinstance(job.result, GraphQueryResult):
            return job.result
        if job.status in GRAPH_TERMINAL:
            error = job.error
            raise AppError(
                error.code if error else 'graph_query_failed',
                error.message if error else '图谱检索未完成',
                502,
            )
        return None
