"""Dispatch due schedules through the normal workspace admission transaction."""

from datetime import UTC, datetime, time, timedelta
from uuid import UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from daip.application.work.agent import WorkAgentService
from daip.application.work.context import WORKSPACE_TIMEZONE
from daip.application.work.snapshots import fingerprint
from daip.modules.work.public import (
    AgentTurn,
    CreateAgentTask,
    CreateWorkSchedule,
    UpdateWorkSchedule,
    WorkScheduleConfig,
    WorkScheduleInfo,
    WorkScheduleRunInfo,
    WorkScheduleStore,
)
from daip.runtime.contracts import RunSnapshot
from daip.shared.errors import AppError
from daip.shared.platform_permissions import require_capability
from daip.shared.principal import Principal
from daip.shared.time import utcnow

BUSY_RECHECK = timedelta(seconds=15)
SCHEDULE_BATCH_SIZE = 10


def next_occurrence(config: WorkScheduleConfig, now: datetime) -> datetime:
    local = now.astimezone(WORKSPACE_TIMEZONE)
    candidate = datetime.combine(local.date(), time.fromisoformat(config.time), WORKSPACE_TIMEZONE)
    if config.weekday is None:
        if candidate <= local:
            candidate += timedelta(days=1)
    else:
        candidate += timedelta(days=(config.weekday - local.weekday()) % 7)
        if candidate <= local:
            candidate += timedelta(days=7)
    return candidate.astimezone(UTC)


class WorkSchedules:
    def __init__(self, work: WorkAgentService) -> None:
        self.work = work
        self.database = work.context.database
        self.store = WorkScheduleStore()

    async def list_schedules(self, principal: Principal) -> list[WorkScheduleInfo]:
        async with self.database.sessions() as session:
            owner = await self.work.current(session, principal, 'read')
            return await self.store.list_owned(session, owner.id)

    async def history(self, principal: Principal, schedule_id: UUID, offset: int) -> list[WorkScheduleRunInfo]:
        async with self.database.sessions() as session:
            owner = await self.work.current(session, principal, 'read')
            await self.store.require(session, schedule_id, owner.id)
            return await self.store.history(session, schedule_id, owner.id, offset=offset)

    async def create(self, principal: Principal, body: CreateWorkSchedule) -> WorkScheduleInfo:
        config = WorkScheduleConfig.model_validate(body.model_dump(exclude={'client_request_id'}))
        schedule_id = uuid5(principal.id, f'workspace-schedule:{body.client_request_id}')
        intent = fingerprint(config.model_dump(mode='json'))
        async with self.database.sessions.begin() as session:
            owner = await self.work.current(session, principal, 'create')
            require_capability(owner, 'work', 'use')
            await self.work.context.runs.lock_request(session, owner.id, schedule_id)
            existing = await self.store.existing(session, schedule_id, owner.id)
            if existing is not None:
                if existing.deleted_at is not None or existing.create_fingerprint != intent:
                    raise AppError('idempotency_conflict', '当前创建请求与原记录不一致，请刷新后再试', 409)
                return self.store.info(existing)
            await self.work.validate_configuration(session, owner, config)
            return await self.store.create(
                session, schedule_id, owner.id, config, intent, next_occurrence(config, utcnow())
            )

    async def update(self, principal: Principal, schedule_id: UUID, body: UpdateWorkSchedule) -> WorkScheduleInfo:
        config = WorkScheduleConfig.model_validate(body.model_dump(exclude={'expected_version', 'enabled'}))
        async with self.database.sessions.begin() as session:
            owner = await self.work.current(session, principal, 'update')
            row = await self.store.require(session, schedule_id, owner.id, lock=True)
            self._require_version(row.version, body.expected_version)
            previous = WorkScheduleConfig.model_validate(row.config)
            if body.enabled or config != previous:
                require_capability(owner, 'work', 'use')
                await self.work.validate_configuration(session, owner, config)
            row.config = config.model_dump(mode='json')
            row.version += 1
            if not body.enabled:
                row.next_run_at = row.available_at = None
            elif row.next_run_at is None or (previous.time, previous.weekday) != (config.time, config.weekday):
                row.next_run_at = row.available_at = next_occurrence(config, utcnow())
            return self.store.info(row)

    async def remove(self, principal: Principal, schedule_id: UUID, expected_version: int) -> None:
        async with self.database.sessions.begin() as session:
            owner = await self.work.current(session, principal, 'delete')
            row = await self.store.require(session, schedule_id, owner.id, lock=True)
            self._require_version(row.version, expected_version)
            row.deleted_at = utcnow()
            row.next_run_at = row.available_at = None
            row.version += 1

    async def run_now(self, principal: Principal, schedule_id: UUID, request_id: UUID) -> WorkScheduleRunInfo:
        occurrence_id = uuid5(schedule_id, f'manual:{request_id}')
        async with self.database.sessions.begin() as session:
            owner = await self.work.current(session, principal, 'use')
            row = await self.store.require(session, schedule_id, owner.id, lock=True)
            existing = await self.store.occurrence(session, schedule_id, owner.id, occurrence_id)
            if existing is not None:
                return existing
            config = WorkScheduleConfig.model_validate(row.config)
            run = await self._enqueue(session, owner, config, occurrence_id)
            self.store.record(session, schedule_id, occurrence_id, None, run_id=run.id)
            await session.flush()
            info = await self.store.occurrence(session, schedule_id, owner.id, occurrence_id)
            assert info is not None
            return info

    async def tick(self) -> None:
        for _ in range(SCHEDULE_BATCH_SIZE):
            async with self.database.sessions.begin() as session:
                now = utcnow()
                row = await self.store.due(session, now)
                if row is None:
                    return
                scheduled_for = row.next_run_at
                assert scheduled_for is not None
                occurrence_id = uuid5(row.id, scheduled_for.isoformat())
                config = WorkScheduleConfig.model_validate(row.config)
                try:
                    async with session.begin_nested():
                        owner = await self.work.current(session, Principal(row.owner_id, '', False), 'use')
                        run = await self._enqueue(session, owner, config, occurrence_id)
                        self.store.record(session, row.id, occurrence_id, scheduled_for, run_id=run.id)
                except AppError as error:
                    if error.code == 'work_busy':
                        row.available_at = now + BUSY_RECHECK
                        continue
                    self.store.record(session, row.id, occurrence_id, scheduled_for, error=error.message[:300])
                row.next_run_at = row.available_at = next_occurrence(config, now)

    async def _enqueue(
        self, session: AsyncSession, owner: Principal, config: WorkScheduleConfig, occurrence_id: UUID
    ) -> RunSnapshot:
        # Skip creating a draft when the user's execution slot is occupied.
        await self.work.context.runs.lock_request(session, owner.id, occurrence_id)
        await self.work.require_owner_idle(session, owner.id)
        task = await self.work.create_in(
            session,
            owner,
            CreateAgentTask(
                client_request_id=occurrence_id,
                model_id=config.model_id,
                skill_slugs=config.skill_slugs,
                goal=config.goal,
            ),
        )
        return await self.work.admit_in(
            session,
            owner,
            task.id,
            AgentTurn(client_request_id=occurrence_id, expected_version=task.version, message=config.goal),
            allow_schedule_drafts=False,
        )

    @staticmethod
    def _require_version(version: int, expected_version: int) -> None:
        if version != expected_version:
            raise AppError('work_schedule_conflict', '计划已更新，请刷新后重试', 409)
