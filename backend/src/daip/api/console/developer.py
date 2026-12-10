from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Response

from daip.api.common.contracts import EmptyRequest
from daip.api.common.dependencies import ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.platform_access import console_access
from daip.application.developer.resources import ResourceAccessInfo, ResourceCandidate
from daip.modules.developer.public import (
    ApplicationCreate,
    ApplicationInfo,
    ApplicationPatch,
    IssuedKey,
    KeyCreate,
    KeyInfo,
    KeyRotate,
    ResourceGrantInfo,
    ResourceGrantRemove,
    ResourceGrantRequest,
    ResourceKind,
    ResourceQuotaRequest,
    list_public_requests,
)
from daip.modules.developer.public import (
    scope_catalog as capabilities,
)
from daip.modules.mcp.public import PublicationCreate, PublicationView
from daip.shared.platform_permissions import require_capability
from daip.shared.principal import Principal

router = APIRouter(prefix='/api/developer/applications', tags=['developer'])
Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]


@router.get('')
@console_access('developer:read')
async def applications(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: Page = 1,
    page_size: PageSize = 20,
    search: str | None = None,
) -> dict[str, object]:
    return await container.applications.list(session, principal, page, page_size, search)


@router.post('', status_code=201)
@console_access('developer:create')
async def create(
    body: ApplicationCreate, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> ApplicationInfo:
    async with session.begin():
        return await container.applications.create(session, principal, body)


@router.get('/scope-catalog')
@console_access('developer:read')
async def scope_catalog(principal: PrincipalDependency) -> dict[str, object]:
    return capabilities(principal)


@router.get('/{application_id}')
@console_access('developer:read')
async def application(
    application_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> ApplicationInfo:
    return container.applications.info(await container.applications.require(session, principal, application_id))


@router.patch('/{application_id}')
@console_access('developer:update')
async def update(
    application_id: UUID,
    body: ApplicationPatch,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> ApplicationInfo:
    async with session.begin():
        return await container.applications.update(session, principal, application_id, body)


@router.delete('/{application_id}')
@console_access('developer:delete')
async def delete(
    application_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> ApplicationInfo:
    async with session.begin():
        return await container.developer_management.transition(session, principal, application_id, 'delete')


@router.post('/{application_id}/enable')
@console_access('developer:toggle')
async def enable(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    _body: EmptyRequest | None = None,
) -> ApplicationInfo:
    async with session.begin():
        return await container.developer_management.transition(session, principal, application_id, 'enable')


@router.post('/{application_id}/disable')
@console_access('developer:toggle')
async def disable(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    _body: EmptyRequest | None = None,
) -> ApplicationInfo:
    async with session.begin():
        return await container.developer_management.transition(session, principal, application_id, 'disable')


@router.get('/{application_id}/keys')
@console_access('developer:read')
async def keys(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: Page = 1,
    page_size: PageSize = 20,
) -> dict[str, object]:
    return await container.keys.list(session, principal, application_id, page, page_size)


@router.get('/{application_id}/agent-candidates')
@console_access('developer:read')
async def agent_candidates(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> dict[str, list[dict[str, object]]]:
    await container.applications.require(session, principal, application_id)
    require_capability(principal, 'agents', 'use')
    rows = await container.agents.application_candidates(session, principal.id, application_id)
    return {'items': [{'id': agent_id, 'name': name} for agent_id, name in rows]}


@router.post('/{application_id}/keys', status_code=201)
@console_access('developer:key_create')
async def issue(
    application_id: UUID,
    body: KeyCreate,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> IssuedKey:
    async with session.begin():
        key = await container.keys.create(session, principal, application_id, body)
        await container.developer_resources.validate_selection(session, principal, application_id, body.resource_grants)
        return key


@router.get('/{application_id}/mcp-publications')
@console_access('developer:read')
async def mcp_publications(
    application_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[PublicationView]:
    principal.require_any_permission('platform:mcp:use', 'platform:mcp:publish')
    await container.applications.require(session, principal, application_id)
    return await container.mcp.publications.for_application(session, application_id)


@router.post('/{application_id}/mcp-publications', status_code=201)
@console_access('developer:grant')
async def publish_mcp_tool(
    application_id: UUID,
    body: PublicationCreate,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> PublicationView:
    require_capability(principal, 'mcp', 'publish')
    async with session.begin():
        await container.applications.require_active_owned(session, principal.id, application_id)
        return await container.mcp.publications.publish(session, application_id, body)


@router.delete('/{application_id}/mcp-publications/{publication_id}', status_code=204)
@console_access('developer:grant')
async def withdraw_mcp_tool(
    application_id: UUID,
    publication_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> Response:
    require_capability(principal, 'mcp', 'publish')
    async with session.begin():
        await container.applications.require(session, principal, application_id, lock=True)
        await container.mcp.publications.withdraw(session, application_id, publication_id)
    return Response(status_code=204)


@router.get('/{application_id}/keys/{key_id}')
@console_access('developer:read')
async def key(
    application_id: UUID,
    key_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> KeyInfo:
    return await container.keys.detail(session, principal, application_id, key_id)


@router.post('/{application_id}/keys/{key_id}/rotate', status_code=201)
@console_access('developer:key_rotate')
async def rotate(
    application_id: UUID,
    key_id: UUID,
    body: KeyRotate,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> IssuedKey:
    async with session.begin():
        return await container.keys.rotate(session, principal, application_id, key_id, body.grace_period_seconds)


@router.post('/{application_id}/keys/{key_id}/revoke')
@console_access('developer:key_revoke')
async def revoke(
    application_id: UUID,
    key_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    _body: EmptyRequest | None = None,
) -> KeyInfo:
    async with session.begin():
        return await container.keys.revoke(session, principal, application_id, key_id)


@router.delete('/{application_id}/keys/{key_id}', status_code=204)
@console_access('developer:key_delete')
async def delete_key(
    application_id: UUID,
    key_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    _body: EmptyRequest | None = None,
) -> Response:
    """Revoke and hide a key while retaining historical billing and task references."""
    async with session.begin():
        await container.keys.delete(session, principal, application_id, key_id)
    return Response(status_code=204)


@router.get('/{application_id}/usage')
@console_access('developer:read')
async def usage(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: Page = 1,
    page_size: PageSize = 20,
    operation: Literal['chat', 'embedding', 'rerank'] | None = None,
    status: Literal['pending', 'known', 'unknown'] | None = None,
) -> dict[str, object]:
    await container.applications.require(session, principal, application_id)
    return await container.usage.application_usage(session, application_id, page, page_size, operation, status)


@router.get('/{application_id}/request-logs')
@console_access('developer:read')
async def request_logs(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: Page = 1,
    page_size: PageSize = 20,
) -> dict[str, object]:
    await container.applications.require(session, principal, application_id)
    return await list_public_requests(session, application_id, page, page_size)


@router.get('/{application_id}/resource-access')
@console_access('developer:read')
async def resource_access_info(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> ResourceAccessInfo:
    return await container.developer_resources.summary(session, principal, application_id)


@router.get('/{application_id}/resource-candidates')
@console_access('developer:read')
async def resource_candidates(
    application_id: UUID,
    kind: ResourceKind,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> list[ResourceCandidate]:
    return await container.developer_resources.candidates(session, principal, application_id, kind)


@router.get('/{application_id}/resources')
@console_access('developer:read')
async def resource_grants(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    kind: ResourceKind | None = None,
) -> list[ResourceGrantInfo]:
    return await container.resource_grants.list(session, principal.id, application_id, kind)


@router.put('/{application_id}/resources/{kind}/{resource_id}')
@console_access('developer:grant')
async def bind_resource(
    application_id: UUID,
    kind: ResourceKind,
    resource_id: UUID,
    body: ResourceGrantRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> ResourceGrantInfo:
    async with session.begin():
        return await container.resource_access.bind(
            session,
            principal,
            application_id,
            kind,
            resource_id,
            list(body.actions),
            expected_version=body.expected_version,
        )


@router.delete('/{application_id}/resources/{kind}/{resource_id}')
@console_access('developer:grant')
async def unbind_resource(
    application_id: UUID,
    kind: ResourceKind,
    resource_id: UUID,
    body: ResourceGrantRemove,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> dict[str, int]:
    async with session.begin():
        version = await container.resource_access.unbind(
            session, principal, application_id, kind, resource_id, expected_version=body.expected_version
        )
        return {'version': version}


@router.patch('/{application_id}/resource-quota')
@console_access(check=Principal.require_admin)
async def resource_quota(
    application_id: UUID,
    body: ResourceQuotaRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> dict[str, int]:
    async with session.begin():
        current = await container.identity.principal_for_user(session, principal.id)
        version = await container.resource_grants.configure_quota(
            session,
            current,
            application_id,
            file_limit=body.source_file_limit,
            byte_limit=body.source_byte_limit,
            expected_version=body.expected_version,
        )
        return {'version': version}
