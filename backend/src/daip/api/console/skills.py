from typing import Annotated
from urllib.parse import quote, unquote_to_bytes
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from daip.api.common.contracts import EmptyRequest
from daip.api.common.dependencies import ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.platform_access import console_access
from daip.modules.skills.public import (
    DraftInfo,
    SkillApplicationInfo,
    SkillCatalog,
    SkillInfo,
    SkillPage,
    SkillStatus,
)
from daip.shared.errors import AppError

router = APIRouter(prefix='/api/skills', tags=['skills'])


class StatusRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: SkillStatus
    expected_version: int = Field(ge=1)


class ContentInfo(BaseModel):
    model_config = ConfigDict(extra='forbid')
    content: str


class PlatformSkillDetail(ContentInfo):
    skill: SkillInfo


class ApplyRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(strict=True, ge=1)
    reason: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500, pattern=r'^[^\x00]+$')
    ]


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    approve: bool = Field(strict=True)
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500, pattern=r'^[^\x00]*$')] = ''

    @model_validator(mode='after')
    def rejection_reason(self) -> 'ReviewRequest':
        if not self.approve and not self.note:
            raise ValueError('请填写驳回原因')
        return self


class WithdrawRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision_id: UUID


@router.get('')
@console_access('skills:read')
async def skills(
    request: Request,
    response: Response,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str, Query(max_length=500)] = '',
    status: SkillStatus | None = None,
    source: SkillCatalog | None = None,
) -> SkillPage:
    # QueryParams uses replacement decoding; reject invalid original search bytes first.
    for parameter in request.scope['query_string'].split(b'&'):
        key, _, value = parameter.partition(b'=')
        if unquote_to_bytes(key.replace(b'+', b' ')) == b'search':
            try:
                unquote_to_bytes(value.replace(b'+', b' ')).decode('utf-8')
            except UnicodeError as error:
                raise AppError('invalid_skill_search', '技能搜索条件必须为有效UTF-8', 422) from error
    response.headers['Cache-Control'] = 'private, no-store'
    return await container.skills.list_skills(
        session, principal.id, page=page, page_size=page_size, search=search, status=status, source=source
    )


@router.get('/available')
@console_access('skills:use')
async def available(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[SkillInfo]:
    return await container.skills.available(session, principal.id)


@router.post('/import/prepare', status_code=201, openapi_extra={'x-transport-policy': 'binary_skill'})
@console_access('skills:read', any_permissions=('platform:skills:create', 'platform:skills:update'))
async def prepare(
    request: Request,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    filename: Annotated[str, Query(min_length=1, max_length=255)],
) -> DraftInfo:
    payload = await request.body()
    async with session.begin():
        return await container.skills.prepare(session, principal, payload, filename=filename)


@router.post('/import/{draft_id}/confirm', status_code=201)
@console_access('skills:read', any_permissions=('platform:skills:create', 'platform:skills:update'))
async def confirm(
    draft_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    _body: EmptyRequest | None = None,
) -> SkillInfo:
    async with session.begin():
        return await container.skills.confirm(session, principal, draft_id)


@router.get('/platform/applications')
@console_access('skills:read')
async def platform_applications(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    review: bool = False,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[SkillApplicationInfo]:
    applications = await container.skills.platform_applications(
        session, principal, review=review, offset=offset, limit=limit
    )
    if review:
        owners = {
            user.id: user
            for user in await container.identity.related_users(session, tuple({item.owner_id for item in applications}))
        }
        for application in applications:
            if owner := owners.get(application.owner_id):
                application.owner_username = owner.username
                application.owner_name = owner.display_name.strip() or owner.username
    visible_decisions = ('approved', 'rejected') if review else ('rejected',)
    reviewer_ids = {
        application.reviewer_id
        for application in applications
        if application.reviewer_id is not None and application.status in visible_decisions
    }
    reviewers = {
        user.id: user
        for user in await container.identity.related_users(session, tuple(reviewer_ids), include_deleted=True)
    }
    for application in applications:
        if (
            application.reviewer_id is not None
            and application.status in visible_decisions
            and (reviewer := reviewers.get(application.reviewer_id))
        ):
            application.reviewer_name = reviewer.display_name.strip() or reviewer.username
            if review:
                application.reviewer_username = reviewer.username
    return applications


@router.get('/platform/applications/{application_id}/content')
@console_access('skills:read')
async def platform_application_content(
    application_id: UUID,
    response: Response,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    review: bool = False,
) -> ContentInfo:
    text = await container.skills.platform_application_content(session, principal, application_id, review=review)
    response.headers['Cache-Control'] = 'no-store'
    return ContentInfo(content=text)


@router.get('/platform/applications/{application_id}/package', response_class=Response)
@console_access('skills:platform_review')
async def platform_application_package(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> Response:
    filename, package = await container.skills.platform_application_package(session, principal, application_id)
    download_name = quote(filename, safe='')
    return Response(
        package,
        media_type='application/zip' if filename.lower().endswith('.zip') else 'text/markdown',
        headers={
            'Content-Disposition': f"attachment; filename=download; filename*=UTF-8''{download_name}",
            'Content-Security-Policy': "default-src 'none'; sandbox",
            'X-Content-Type-Options': 'nosniff',
            'Cache-Control': 'private, no-store',
        },
    )


@router.post('/platform/applications/{application_id}/review')
@console_access('skills:platform_review')
async def review_application(
    application_id: UUID,
    body: ReviewRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> SkillApplicationInfo:
    async with session.begin():
        result = await container.skills.finish_platform_application(
            session,
            principal,
            application_id,
            status='approved' if body.approve else 'rejected',
            note=body.note,
            load_applicant=container.identity.principal_for_user,
        )
        await container.operations.record(
            session,
            principal=principal,
            action='skill.platform.' + result.status,
            resource_type='skill',
            resource_id=str(result.skill_id),
        )
        result.reviewer_name = principal.display_name.strip() or principal.username
        result.reviewer_username = principal.username
        return result


@router.post('/platform/applications/{application_id}/withdraw')
@console_access('skills:read')
async def withdraw_application(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    _body: EmptyRequest | None = None,
) -> SkillApplicationInfo:
    async with session.begin():
        result = await container.skills.finish_platform_application(
            session, principal, application_id, status='withdrawn'
        )
        await container.operations.record(
            session,
            principal=principal,
            action='skill.platform.application_withdraw',
            resource_type='skill',
            resource_id=str(result.skill_id),
        )
        return result


@router.get('/platform/{skill_id}')
@console_access('skills:read')
async def platform_detail(
    skill_id: UUID,
    response: Response,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> PlatformSkillDetail:
    skill, text = await container.skills.platform_detail(session, skill_id)
    response.headers['Cache-Control'] = 'no-store'
    return PlatformSkillDetail(skill=skill, content=text)


@router.get('/{skill_id}')
@console_access('skills:read')
async def get(
    skill_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> SkillInfo:
    return await container.skills.get(session, principal.id, skill_id)


@router.get('/{skill_id}/content')
@console_access('skills:read')
async def content(
    skill_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> ContentInfo:
    return ContentInfo(content=await container.skills.content(session, principal.id, skill_id))


@router.get('/{skill_id}/references')
@console_access('skills:read')
async def list_references(
    skill_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> dict[str, list[dict[str, object]]]:
    return await container.skill_management.references(session, principal, skill_id)


@router.put('/{skill_id}/platform')
@console_access('skills:platform_publish')
async def apply_platform(
    skill_id: UUID,
    body: ApplyRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> SkillApplicationInfo:
    async with session.begin():
        result = await container.skills.apply_platform(session, principal, skill_id, body.expected_version, body.reason)
        await container.operations.record(
            session,
            principal=principal,
            action='skill.platform.apply',
            resource_type='skill',
            resource_id=str(skill_id),
        )
        return result


@router.delete('/{skill_id}/platform', status_code=204)
@console_access('skills:platform_publish')
async def withdraw_platform(
    skill_id: UUID,
    body: WithdrawRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> Response:
    async with session.begin():
        await container.skills.withdraw_platform(session, principal, skill_id, body.expected_revision_id)
        await container.operations.record(
            session,
            principal=principal,
            action='skill.platform.withdraw',
            resource_type='skill',
            resource_id=str(skill_id),
        )
    return Response(status_code=204)


@router.patch('/{skill_id}/status')
@console_access('skills:read')
async def status(
    skill_id: UUID,
    body: StatusRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> SkillInfo:
    async with session.begin():
        return await container.skill_commands.status(session, principal, skill_id, **body.model_dump())


@router.delete('/{skill_id}')
@console_access('skills:delete')
async def remove(
    skill_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    _body: EmptyRequest | None = None,
) -> SkillInfo:
    async with session.begin():
        return await container.skill_commands.remove(session, principal, skill_id)
