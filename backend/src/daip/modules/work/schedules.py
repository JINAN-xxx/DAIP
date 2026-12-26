"""Owned workspace schedules and their native run projections."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from daip.modules.work.agent_contracts import WorkModelConfiguration
from daip.modules.work.base import Input, Version, safe_text
from daip.modules.work.orm import WorkSchedule, WorkScheduleRun, WorkTask
from daip.runtime.contracts import RunStatus
from daip.runtime.orm import Run
from daip.shared.errors import AppError


class WorkScheduleDraft(Input):
    title: Annotated[str, Field(min_length=1, max_length=100)]
    goal: Annotated[str, Field(min_length=1, max_length=32000)]
    time: Annotated[str, Field(pattern=r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')]
    weekday: Annotated[int, Field(strict=True, ge=0, le=6)] | None = None

    @field_validator('title', 'goal')
    @classmethod
    def valid_text(cls, value: str) -> str:
        text = safe_text(value).strip()
        if not text:
            raise ValueError('请输入任务名称和任务指令')
        return text


class WorkScheduleConfig(WorkModelConfiguration, WorkScheduleDraft):
    pass


class CreateWorkSchedule(WorkScheduleConfig):
    client_request_id: UUID


class UpdateWorkSchedule(WorkScheduleConfig):
    expected_version: Version
    enabled: bool = Field(strict=True)


class RunWorkSchedule(Input):
    client_request_id: UUID


class WorkScheduleInfo(BaseModel):
    id: UUID
    configuration: WorkScheduleConfig
    version: int
    next_run_at: datetime | None
    waiting_for_capacity: bool
    created_at: datetime


class WorkScheduleRunInfo(BaseModel):
    id: UUID
    task_id: UUID | None = None
    run_id: UUID | None
    scheduled_for: datetime | None
    created_at: datetime
    status: RunStatus | Literal['waiting_approval', 'waiting_input']
    error: str | None


class WorkScheduleStore:
    @staticmethod
    def info(row: WorkSchedule) -> WorkScheduleInfo:
        return WorkScheduleInfo(
            id=row.id,
            configuration=WorkScheduleConfig.model_validate(row.config),
            version=row.version,
            next_run_at=row.next_run_at,
            waiting_for_capacity=bool(row.next_run_at and row.available_at and row.available_at > row.next_run_at),
            created_at=row.created_at,
        )

    async def list_owned(self, session: AsyncSession, owner_id: UUID) -> list[WorkScheduleInfo]:
        rows = await session.scalars(
            select(WorkSchedule)
            .where(WorkSchedule.owner_id == owner_id, WorkSchedule.deleted_at.is_(None))
            .order_by(WorkSchedule.created_at.desc(), WorkSchedule.id)
        )
        return [self.info(row) for row in rows]

    async def existing(self, session: AsyncSession, schedule_id: UUID, owner_id: UUID) -> WorkSchedule | None:
        rows = await session.scalars(
            select(WorkSchedule).where(WorkSchedule.id == schedule_id, WorkSchedule.owner_id == owner_id)
        )
        return rows.one_or_none()

    async def require(
        self, session: AsyncSession, schedule_id: UUID, owner_id: UUID, *, lock: bool = False
    ) -> WorkSchedule:
        query = select(WorkSchedule).where(
            WorkSchedule.id == schedule_id, WorkSchedule.owner_id == owner_id, WorkSchedule.deleted_at.is_(None)
        )
        if lock:
            query = query.with_for_update()
        row = await session.scalar(query)
        if row is None:
            raise AppError('work_schedule_not_found', '自动化任务不存在', 404)
        return row

    async def create(
        self,
        session: AsyncSession,
        schedule_id: UUID,
        owner_id: UUID,
        config: WorkScheduleConfig,
        fingerprint: str,
        next_run_at: datetime,
    ) -> WorkScheduleInfo:
        row = WorkSchedule(
            id=schedule_id,
            owner_id=owner_id,
            config=config.model_dump(mode='json'),
            create_fingerprint=fingerprint,
            next_run_at=next_run_at,
            available_at=next_run_at,
        )
        session.add(row)
        await session.flush()
        return self.info(row)

    async def due(self, session: AsyncSession, now: datetime) -> WorkSchedule | None:
        rows = await session.scalars(
            select(WorkSchedule)
            .where(WorkSchedule.available_at <= now, WorkSchedule.deleted_at.is_(None))
            .order_by(WorkSchedule.available_at, WorkSchedule.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        return rows.one_or_none()

    @staticmethod
    def record(
        session: AsyncSession,
        schedule_id: UUID,
        occurrence_id: UUID,
        scheduled_for: datetime | None,
        *,
        run_id: UUID | None = None,
        error: str | None = None,
    ) -> None:
        session.add(
            WorkScheduleRun(
                id=occurrence_id,
                schedule_id=schedule_id,
                scheduled_for=scheduled_for,
                run_id=run_id,
                error_message=error,
            )
        )

    async def history(
        self, session: AsyncSession, schedule_id: UUID, owner_id: UUID, *, offset: int = 0
    ) -> list[WorkScheduleRunInfo]:
        return await self._run_items(session, schedule_id, owner_id, offset=offset)

    async def occurrence(
        self, session: AsyncSession, schedule_id: UUID, owner_id: UUID, occurrence_id: UUID
    ) -> WorkScheduleRunInfo | None:
        rows = await self._run_items(session, schedule_id, owner_id, occurrence_id=occurrence_id)
        return rows[0] if rows else None

    async def _run_items(
        self,
        session: AsyncSession,
        schedule_id: UUID,
        owner_id: UUID,
        *,
        offset: int = 0,
        occurrence_id: UUID | None = None,
    ) -> list[WorkScheduleRunInfo]:
        query = (
            select(WorkScheduleRun, Run.status, Run.error_message, WorkTask.id, WorkTask.execution_state)
            .join(WorkSchedule, WorkSchedule.id == WorkScheduleRun.schedule_id)
            .outerjoin(Run, Run.id == WorkScheduleRun.run_id)
            .outerjoin(
                WorkTask,
                (WorkTask.id == Run.resource_id) & (WorkTask.owner_id == owner_id) & WorkTask.deleted_at.is_(None),
            )
            .where(WorkSchedule.id == schedule_id, WorkSchedule.owner_id == owner_id, WorkSchedule.deleted_at.is_(None))
        )
        if occurrence_id is not None:
            query = query.where(WorkScheduleRun.id == occurrence_id)
        rows = await session.execute(
            query.order_by(WorkScheduleRun.created_at.desc(), WorkScheduleRun.id).offset(offset).limit(20)
        )
        return [
            WorkScheduleRunInfo(
                id=row.id,
                task_id=task_id,
                run_id=row.run_id,
                scheduled_for=row.scheduled_for,
                created_at=row.created_at,
                status=task_state if task_state in {'waiting_approval', 'waiting_input'} else status or 'failed',
                error=row.error_message or run_error,
            )
            for row, status, run_error, task_id, task_state in rows
        ]
