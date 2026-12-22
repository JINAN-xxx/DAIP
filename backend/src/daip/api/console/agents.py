from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response

from daip.api.common.contracts import EmptyRequest
from daip.api.common.dependencies import ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.file_content import file_content_response
from daip.api.common.platform_access import console_access
from daip.modules.agents.public import (
    AgentConfig,
    AgentCreate,
    AgentInfo,
    AgentKnowledgeRequest,
    AgentPage,
    AgentSummary,
    AgentUpdate,
    AssistantConversationInfo,
    PlazaApplicationInfo,
    PlazaAssistant,
    PlazaAssistantPage,
    PlazaDecision,
    PlazaDepartment,
    PlazaPublishRequest,
    PreviewRequest,
    VersionRequest,
)
from daip.modules.knowledge.public import PreparationInfo, RerankPolicy
from daip.runtime.contracts import RunSnapshot

router = APIRouter(prefix='/api/agents', tags=['agents'])


@router.get('')
@console_access('agents:read')
async def list_agents(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str, Query(max_length=100)] = '',
    status: Literal['enabled', 'disabled'] | None = None,
) -> AgentPage:
    return await container.agents.list_agents(
        session, principal, page=page, page_size=page_size, search=search, status=status
    )


@router.get('/available')
@console_access(any_permissions=('platform:agents:read', 'platform:work:read'))
async def available(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[AgentSummary]:
    return await container.agent_management.available(session, principal)


@router.get('/plaza')
@console_access('agents:read')
async def plaza_list(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 12,
    search: Annotated[str, Query(max_length=100)] = '',
) -> PlazaAssistantPage:
    return await container.agents.plaza_page(session, principal, search=search, page=page, page_size=page_size)


@router.get('/plaza/departments')
@console_access('agents:read')
async def plaza_departments(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[PlazaDepartment]:
    principal.require_any_permission('platform:agents:plaza_publish', 'platform:agents:plaza_review')
    return [
        PlazaDepartment(id=identifier, name=name)
        for identifier, name in await container.identity.active_departments(session)
    ]


@router.get('/plaza/history')
@console_access('agents:read')
async def plaza_history(
    container: ContainerDependency, principal: PrincipalDependency, before: UUID | None = None
) -> list[AssistantConversationInfo]:
    return await container.assistant_conversations.plaza_history(principal, before=before)


@router.get('/plaza/applications')
@console_access('agents:read')
async def plaza_applications(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    review: bool = False,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[PlazaApplicationInfo]:
    applications = await container.agents.plaza_applications(
        session, principal, review=review, offset=offset, limit=limit
    )
    if review:
        owners = {
            user.id: user
            for user in await container.identity.related_users(session, tuple({item.owner_id for item in applications}))
        }
        model_names = await container.models.catalog.related_names(
            session, {item.config.model_id for item in applications}
        )
        knowledge_names = await container.knowledge.related_owned_names(
            session, {(item.owner_id, base_id) for item in applications for base_id in item.config.knowledge_base_ids}
        )
        for item in applications:
            if owner := owners.get(item.owner_id):
                item.owner_username = owner.username
                item.owner_name = owner.display_name.strip() or owner.username
            item.model_name = model_names.get(item.config.model_id)
            item.knowledge_base_names = {
                base_id: knowledge_names[item.owner_id, base_id]
                for base_id in item.config.knowledge_base_ids
                if (item.owner_id, base_id) in knowledge_names
            }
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


@router.post('/plaza/applications/{application_id}/review')
@console_access('agents:plaza_review')
async def plaza_review(
    application_id: UUID,
    body: PlazaDecision,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> PlazaApplicationInfo:
    async with session.begin():
        result = await container.agent_management.review_plaza(session, principal, application_id, body)
        await container.operations.record(
            session,
            principal=principal,
            action='agent.plaza.' + result.status,
            resource_type='agent',
            resource_id=str(result.agent_id),
        )
        result.reviewer_name = principal.display_name.strip() or principal.username
        result.reviewer_username = principal.username
        return result


@router.post('/plaza/applications/{application_id}/withdraw')
@console_access('agents:read')
async def plaza_withdraw(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    _body: EmptyRequest | None = None,
) -> PlazaApplicationInfo:
    async with session.begin():
        result = await container.agents.finish_plaza_application(session, principal, application_id, status='withdrawn')
        await container.operations.record(
            session,
            principal=principal,
            action='agent.plaza.application_withdraw',
            resource_type='agent',
            resource_id=str(result.agent_id),
        )
        return result


@router.get('/plaza/{agent_id}')
@console_access('agents:read')
async def plaza_get(
    agent_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> PlazaAssistant:
    return await container.agents.plaza_detail(session, principal, agent_id)


@router.put('/{agent_id}/plaza')
@console_access('agents:plaza_publish')
async def plaza_publish(
    agent_id: UUID,
    body: PlazaPublishRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> PlazaApplicationInfo:
    async with session.begin():
        result = await container.agent_management.publish_plaza(session, principal, agent_id, body)
        await container.operations.record(
            session, principal=principal, action='agent.plaza.apply', resource_type='agent', resource_id=str(agent_id)
        )
        return result


@router.delete('/{agent_id}/plaza', status_code=204)
@console_access('agents:read')
async def plaza_unpublish(
    agent_id: UUID,
    body: VersionRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> Response:
    async with session.begin():
        await container.agents.unpublish_plaza(session, principal, agent_id, body.expected_version)
        await container.operations.record(
            session,
            principal=principal,
            action='agent.plaza.withdraw',
            resource_type='agent',
            resource_id=str(agent_id),
        )
    return Response(status_code=204)


@router.post('/knowledge-policy')
@console_access('agents:read')
async def knowledge_policy(
    body: AgentKnowledgeRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> RerankPolicy:
    return await container.agent_management.knowledge_policy(session, principal, body.knowledge_base_ids)


@router.post('', status_code=201)
@console_access('agents:create')
async def create(
    body: AgentCreate, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> AgentInfo:
    async with session.begin():
        return await container.agent_management.create(
            session,
            principal,
            AgentConfig.model_validate(body.model_dump(exclude={'client_request_id'})),
            body.client_request_id,
        )


@router.get('/{agent_id}')
@console_access('agents:read')
async def get(
    agent_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> AgentInfo:
    return await container.agents.get(session, principal, agent_id)


@router.patch('/{agent_id}')
@console_access('agents:update')
async def update(
    agent_id: UUID,
    body: AgentUpdate,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> AgentInfo:
    async with session.begin():
        return await container.agent_management.update(session, principal, agent_id, body)


@router.post('/{agent_id}/enable')
@console_access('agents:publish')
async def enable(
    agent_id: UUID,
    body: VersionRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> AgentInfo:
    async with session.begin():
        return await container.agent_management.enable(session, principal, agent_id, body.expected_version)


@router.post('/{agent_id}/disable')
@console_access('agents:publish')
async def disable(
    agent_id: UUID,
    body: VersionRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> AgentInfo:
    async with session.begin():
        return await container.agents.set_enabled(session, principal, agent_id, body.expected_version, False)


@router.delete('/{agent_id}')
@console_access('agents:delete')
async def remove(
    agent_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    _body: EmptyRequest | None = None,
) -> AgentInfo:
    async with session.begin():
        return await container.agent_management.remove(session, principal, agent_id)


@router.get('/{agent_id}/preview/{run_id}/files/{file_id}/download')
@console_access('agents:debug', 'agents:execute_skill', 'skills:use')
async def preview_output(
    agent_id: UUID,
    run_id: UUID,
    file_id: UUID,
    request: Request,
    container: ContainerDependency,
    principal: PrincipalDependency,
) -> Response:
    info, content = await container.agent_runs.preview_output_file(principal, agent_id, run_id, file_id)
    return await file_content_response(request, container, principal, info, content)


@router.post('/{agent_id}/preview', status_code=202)
@console_access('agents:debug')
async def preview(
    agent_id: UUID,
    body: PreviewRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> RunSnapshot | PreparationInfo:
    async with session.begin():
        agent = await container.agents.get(session, principal, agent_id)
    if agent.knowledge_base_ids:
        return await container.agent_runs.prepare_knowledge_agent(principal, agent_id, body)
    async with session.begin():
        return await container.agent_runs.preview(session, principal, agent_id, body)
