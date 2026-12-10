from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response

from daip.api.common.dependencies import ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.platform_access import console_access
from daip.application.admin.notices import PublishedNoticePage
from daip.modules.operations.public import (
    CreateNotice,
    LogInfo,
    LogKind,
    LogOutcome,
    NoticeInfo,
    NoticeKind,
    NoticeStatus,
    Page,
    PatchNotice,
)

router = APIRouter(prefix='/api/admin', tags=['admin-operations'])
PageNumber = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]
Search = Annotated[str, Query(max_length=500)]
ExpectedVersion = Annotated[int, Query(ge=1)]


@router.get('/notices/published')
@console_access()
async def published_notices(
    response: Response,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: PageNumber = 1,
    page_size: PageSize = 20,
    include_approvals: bool = False,
) -> PublishedNoticePage:
    output = await container.published_notices.read(
        session, principal, page=page, page_size=page_size, include_approvals=include_approvals
    )
    response.headers['Cache-Control'] = 'private, no-store'
    return output


@router.get('/notices')
@console_access(permission='system:notices:read')
async def notices(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    search: Search = '',
    page: PageNumber = 1,
    page_size: PageSize = 20,
    status: NoticeStatus | None = None,
    kind: NoticeKind | None = None,
) -> Page[NoticeInfo]:
    return await container.operations.list_notices(
        session, principal, search=search, page=page, page_size=page_size, status=status, kind=kind
    )


@router.post('/notices', status_code=201)
@console_access(permission='system:notices:create')
async def create_notice(
    body: CreateNotice,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> NoticeInfo:
    async with session.begin():
        return await container.operations.create_notice(session, principal, body)


@router.get('/notices/{notice_id}')
@console_access(permission='system:notices:read')
async def notice(
    notice_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> NoticeInfo:
    return await container.operations.get_notice(session, principal, notice_id)


@router.patch('/notices/{notice_id}')
@console_access(any_permissions=('system:notices:update', 'system:notices:publish'))
async def update_notice(
    notice_id: UUID,
    body: PatchNotice,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> NoticeInfo:
    async with session.begin():
        return await container.operations.update_notice(session, principal, notice_id, body)


@router.delete('/notices/{notice_id}', status_code=204)
@console_access(permission='system:notices:delete')
async def delete_notice(
    notice_id: UUID,
    expected_version: ExpectedVersion,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> Response:
    async with session.begin():
        await container.operations.delete_notice(session, principal, notice_id, expected_version=expected_version)
    return Response(status_code=204)


@router.get('/logs')
@console_access(permission='system:logs:read')
async def logs(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    search: Search = '',
    page: PageNumber = 1,
    page_size: PageSize = 20,
    kind: LogKind | None = None,
    outcome: LogOutcome | None = None,
) -> Page[LogInfo]:
    return await container.operations.list_logs(
        session, principal, search=search, page=page, page_size=page_size, kind=kind, outcome=outcome
    )
