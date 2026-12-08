from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field

from zhiheng.api.common.dependencies import ContainerDependency, PrincipalDependency, SessionDependency
from zhiheng.modules.operations.public import (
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
from zhiheng.shared.platform_permissions import has_capability

router = APIRouter(prefix='/api/admin', tags=['admin-operations'])
PageNumber = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]
Search = Annotated[str, Query(max_length=500)]
ExpectedVersion = Annotated[int, Query(ge=1)]


class ApprovalNotice(BaseModel):
    id: str
    title: str
    content: str
    module: Literal['agents', 'skills']
    view: Literal['review', 'mine']
    occurred_at: datetime


class PublishedNoticePage(Page[NoticeInfo]):
    approvals: list[ApprovalNotice] = Field(default_factory=list)


@router.get('/notices/published')
async def published_notices(
    response: Response,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: PageNumber = 1,
    page_size: PageSize = 20,
    include_approvals: bool = False,
) -> PublishedNoticePage:
    notices = await container.operations.published_notices(session, principal, page=page, page_size=page_size)
    output = PublishedNoticePage.model_validate(notices, from_attributes=True)
    response.headers['Cache-Control'] = 'private, no-store'
    if include_approvals:
        output.approvals = await _approval_notices(container, principal, session)
    return output


async def _approval_notices(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[ApprovalNotice]:
    notices = []
    modules: tuple[Literal['agents', 'skills'], ...] = ('agents', 'skills')
    status_labels = {'pending': '待审批', 'approved': '已通过', 'rejected': '已驳回'}
    for module in modules:
        if not has_capability(principal, module):
            continue
        service = container.agents if module == 'agents' else container.skills
        label = '智能助手' if module == 'agents' else '技能'
        permission = 'plaza_review' if module == 'agents' else 'platform_review'
        updates = await service.approval_updates(session, principal, review=False)
        if has_capability(principal, module, permission):
            updates.extend(await service.approval_updates(session, principal, review=True))
        for item in updates:
            review = item.status == 'pending'
            notices.append(
                ApprovalNotice(
                    id=f'approval:{module}:{item.id}:{item.status}',
                    title=f'{label}上架{status_labels[item.status]}',
                    content=item.name
                    if review or not item.review_note
                    else f'{item.name}。审批意见：{item.review_note}',
                    module=module,
                    view='review' if review else 'mine',
                    occurred_at=item.occurred_at,
                )
            )
    return sorted(notices, key=lambda notice: (notice.occurred_at, notice.id), reverse=True)


@router.get('/notices')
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
async def create_notice(
    body: CreateNotice,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> NoticeInfo:
    async with session.begin():
        return await container.operations.create_notice(session, principal, body)


@router.get('/notices/{notice_id}')
async def notice(
    notice_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> NoticeInfo:
    return await container.operations.get_notice(session, principal, notice_id)


@router.patch('/notices/{notice_id}')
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
