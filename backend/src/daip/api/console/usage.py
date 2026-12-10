from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query

from daip.api.common.dependencies import ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.platform_access import console_access
from daip.modules.billing.public import (
    DepartmentUsageMember,
    DepartmentUsageRecord,
    DepartmentUsageSummary,
    TokenManagementService,
    TokenReconcile,
    UsageRecord,
    UsageSummary,
)
from daip.shared.errors import AppError

router = APIRouter(prefix='/api/usage', tags=['usage'])


@router.get('')
@console_access(any_permissions=('platform:usage:read', 'ai:credits:read'))
async def usage(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    user_id: UUID | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 100,
    source: Annotated[str | None, Query(max_length=24)] = None,
    status: Literal['pending', 'unknown', 'known'] | None = None,
    include_trend: bool = False,
) -> UsageSummary:
    target = user_id or principal.id
    if target != principal.id:
        principal.require_permission('ai:credits:read')
        await container.identity.directory_user(session, principal, target)
    result = await container.metering.summary(
        session,
        target,
        page=page,
        page_size=page_size,
        source=source,
        status=status,
        include_trend=include_trend,
    )
    result.points_enabled = (await container.credits.queries.state(session)).enabled
    return result


async def _department_scope(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> tuple[UUID, ...]:
    principal.require_any_permission('platform:usage:department_usage', 'platform:usage:department_usage_tree')
    return await container.identity.department_scope(
        session, principal, descendants=principal.has_any_permission('platform:usage:department_usage_tree')
    )


@router.get('/department')
@console_access(any_permissions=('platform:usage:department_usage', 'platform:usage:department_usage_tree'))
async def department_usage(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    since: datetime | None = None,
    until: datetime | None = None,
    model_id: UUID | None = None,
    model_search: Annotated[str, Query(max_length=200, pattern=r'^[^\x00]*$')] = '',
    member_page: Annotated[int, Query(ge=1)] = 1,
) -> DepartmentUsageSummary:
    if any(value is not None and value.utcoffset() is None for value in (since, until)):
        raise AppError('invalid_usage_range', '用量日期必须包含时区', 422)
    if since is not None and until is not None and since >= until:
        raise AppError('invalid_usage_range', '结束时间必须晚于开始时间', 422)
    departments = await _department_scope(container, principal, session)
    model_search = model_search.strip()
    model_ids = await container.models.catalog.matching_name_ids(session, model_search) if model_search else None
    summary = await container.metering.department_usage(
        session,
        departments,
        page=page,
        page_size=page_size,
        since=since,
        until=until,
        model_id=model_id,
        matching_model_ids=model_ids,
        member_page=member_page,
    )
    labels = await container.models.catalog.related_names(session, {record.model_id for record in summary.records})
    for record in summary.records:
        record.model_name = labels.get(record.model_id)
    usage_entries: list[DepartmentUsageRecord | DepartmentUsageMember] = [
        *summary.records,
        *summary.members,
        *summary.chart_members,
    ]
    names = await container.identity.related_user_names(
        session, tuple(dict.fromkeys(entry.user_id for entry in usage_entries))
    )
    for entry in usage_entries:
        entry.user_name = names.get(entry.user_id)
    return summary


@router.get('/department/{run_id}')
@console_access(any_permissions=('platform:usage:department_usage', 'platform:usage:department_usage_tree'))
async def department_record(
    run_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> DepartmentUsageRecord:
    departments = await _department_scope(container, principal, session)
    record = await container.metering.department_record(session, departments, run_id)
    labels = await container.models.catalog.related_names(session, {record.model_id})
    record.model_name = labels.get(record.model_id)
    names = await container.identity.related_user_names(session, (record.user_id,))
    record.user_name = names.get(record.user_id)
    return record


@router.post('/{run_id}/reconcile')
@console_access(any_permissions=('ai:credits:reconcile',))
async def reconcile(
    run_id: UUID,
    body: TokenReconcile,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> UsageRecord:
    principal.require_permission('ai:credits:reconcile')
    async with session.begin():
        result = await TokenManagementService(container.metering).reconcile(session, principal, run_id, body)
        await container.operations.record(
            session,
            principal=principal,
            action='usage.reconcile',
            resource_type='run',
            resource_id=str(run_id),
            message='Token 未知用量已核对',
        )
        return result
