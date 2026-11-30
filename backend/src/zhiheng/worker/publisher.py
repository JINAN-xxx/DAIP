"""Transport durable deliveries without taking an execution slot."""

import asyncio
import logging
from uuid import UUID

from arq.connections import ArqRedis

from zhiheng.application.execution.dispatch import MODEL_TYPE_PATH, execution_lane
from zhiheng.application.execution.run_policy import run_policy
from zhiheng.bootstrap.container import Container
from zhiheng.runtime.outbox import OutboxDelivery
from zhiheng.shared.errors import AppError

logger = logging.getLogger(__name__)
OUTBOX_BATCH_SIZE = 16


async def _deliver(container: Container, queue: ArqRedis, delivery: OutboxDelivery) -> UUID:
    try:
        policy = run_policy(delivery.resource_type)
    except AppError as error:
        if error.code != 'execution_resource_unsupported':
            raise
        logger.warning('Deferred unsupported outbox delivery run_id=%s', delivery.run_id)
        return delivery.id

    lane = execution_lane(delivery.hint) if policy.lane == 'by_model' else policy.lane
    queue_name = (
        container.settings.worker_workspace_queue
        if lane == 'workspace'
        else container.settings.worker_short_queue
        if lane == 'short'
        else container.settings.worker_queue
    )
    function = 'execute_workspace' if lane == 'workspace' else 'execute_chat'
    await queue.enqueue_job(function, str(delivery.run_id), _job_id=str(delivery.id), _queue_name=queue_name)
    return delivery.id


async def publish_outbox(container: Container, queue: ArqRedis) -> None:
    async with container.database.sessions() as session:
        pending = await container.outbox.pending(session, payload_path=MODEL_TYPE_PATH)
    for offset in range(0, len(pending), OUTBOX_BATCH_SIZE):
        batch = pending[offset : offset + OUTBOX_BATCH_SIZE]
        results = await asyncio.gather(
            *(_deliver(container, queue, delivery) for delivery in batch), return_exceptions=True
        )
        attempts = [result for result in results if isinstance(result, UUID)]
        if attempts:
            async with container.database.sessions.begin() as session:
                await container.outbox.mark_attempted(session, attempts)
        for result in results:
            if isinstance(result, BaseException):
                raise result


async def publish_knowledge(container: Container, queue: ArqRedis) -> None:
    async with container.database.sessions() as session:
        builds = await container.knowledge_jobs.store.pending(session)
        preparations = await container.knowledge_preparation.store.pending(session)
        generations = await container.knowledge_jobs.generations.pending(session)
    for kind, jobs, queue_name in (
        ('build', builds, container.settings.worker_knowledge_queue),
        ('retrieval', preparations, container.settings.worker_retrieval_queue),
    ):
        for job_id, version in jobs:
            await queue.enqueue_job(
                'execute_knowledge',
                str(job_id),
                kind,
                _job_id=f'knowledge:{kind}:{job_id}:{version}',
                _queue_name=queue_name,
            )
    for generation_id in generations:
        await queue.enqueue_job(
            'execute_knowledge',
            str(generation_id),
            'gc',
            _job_id=f'knowledge:gc:{generation_id}',
            _queue_name=container.settings.worker_knowledge_queue,
        )
