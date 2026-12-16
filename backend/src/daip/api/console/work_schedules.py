"""Console API for owned workspace automation."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response

from daip.api.common.dependencies import ContainerDependency, PrincipalDependency
from daip.api.common.platform_access import console_access
from daip.modules.work.public import (
    CreateWorkSchedule,
    RunWorkSchedule,
    UpdateWorkSchedule,
    WorkScheduleInfo,
    WorkScheduleRunInfo,
)

router = APIRouter(prefix='/api/work/schedules', tags=['work'])


@router.get('')
@console_access('work:read')
async def schedules(container: ContainerDependency, principal: PrincipalDependency) -> list[WorkScheduleInfo]:
    return await container.work_schedules.list_schedules(principal)


@router.post('', status_code=201)
@console_access('work:create')
async def create_schedule(
    body: CreateWorkSchedule, container: ContainerDependency, principal: PrincipalDependency
) -> WorkScheduleInfo:
    return await container.work_schedules.create(principal, body)


@router.patch('/{schedule_id}')
@console_access('work:update')
async def update_schedule(
    schedule_id: UUID, body: UpdateWorkSchedule, container: ContainerDependency, principal: PrincipalDependency
) -> WorkScheduleInfo:
    return await container.work_schedules.update(principal, schedule_id, body)


@router.delete('/{schedule_id}', status_code=204)
@console_access('work:delete')
async def remove_schedule(
    schedule_id: UUID,
    expected_version: Annotated[int, Query(ge=1)],
    container: ContainerDependency,
    principal: PrincipalDependency,
) -> Response:
    await container.work_schedules.remove(principal, schedule_id, expected_version)
    return Response(status_code=204)


@router.get('/{schedule_id}/runs')
@console_access('work:read')
async def schedule_history(
    schedule_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> list[WorkScheduleRunInfo]:
    return await container.work_schedules.history(principal, schedule_id, offset)


@router.post('/{schedule_id}/runs', status_code=202)
@console_access('work:use')
async def run_schedule(
    schedule_id: UUID, body: RunWorkSchedule, container: ContainerDependency, principal: PrincipalDependency
) -> WorkScheduleRunInfo:
    return await container.work_schedules.run_now(principal, schedule_id, body.client_request_id)
