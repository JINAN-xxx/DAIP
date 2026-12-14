"""Shared admission for assistant and workspace sandbox leases."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from uuid import UUID, uuid5

from daip.infrastructure.database import Database
from daip.modules.work.public import WorkAgentStore, WorkSandboxInfo
from daip.runtime.contracts import ClaimedRun
from daip.runtime.runs import RunStore
from daip.shared.errors import AppError
from daip.shared.time import utcnow

_SANDBOX_LOCK_OWNER = UUID(int=0)
_WORKSPACE_LOCK = uuid5(_SANDBOX_LOCK_OWNER, 'workspace-sandbox-slots')
_ASSISTANT_LOCK = uuid5(_SANDBOX_LOCK_OWNER, 'assistant-sandbox-slots')


async def reserve_sandbox_slot(
    database: Database,
    runs: RunStore,
    store: WorkAgentStore,
    claim: ClaimedRun,
    *,
    task_id: UUID | None,
    limit: int,
    image: str,
    lifetime: int,
    deadline: datetime,
    on_wait: Callable[[], Awaitable[None]],
) -> WorkSandboxInfo:
    workspace = task_id is not None
    lock = _WORKSPACE_LOCK if workspace else _ASSISTANT_LOCK
    waiting = False
    while utcnow() < deadline:
        async with database.sessions.begin() as session:
            await runs.lock_request(session, _SANDBOX_LOCK_OWNER, lock)
            if await store.sandbox_slot_count(session, workspace=workspace) < limit:
                return await store.reserve_sandbox(
                    session,
                    task_id,
                    claim.id,
                    claim.attempt_id,
                    image=image,
                    expires_at=utcnow() + timedelta(seconds=lifetime + 180),
                )
        if not waiting:
            waiting = True
            await on_wait()
        await asyncio.sleep(max(0, min(0.5, (deadline - utcnow()).total_seconds())))
    raise AppError('work_budget_exhausted', '等待执行环境已超时，可以继续任务', 409)
