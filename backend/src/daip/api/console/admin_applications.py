"""Platform application controls expose quotas and switches, never personal contents or keys."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from daip.api.common.dependencies import ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.platform_access import console_access
from daip.application.developer.governance import ApplicationGovernanceDetail
from daip.modules.developer.public import (
    ApplicationGovernanceInfo,
    ApplicationGovernancePage,
    ApplicationGovernanceState,
    ResourceQuotaRequest,
)

router = APIRouter(prefix='/api/admin/applications', tags=['admin-applications'])


@router.get('')
@console_access()
async def applications(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    owner_id: UUID | None = None,
    owner_search: Annotated[str, Query(max_length=200, pattern=r'^[^\x00]*$')] = '',
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ApplicationGovernancePage:
    return await container.applications.governance_list(
        session, principal, owner_id=owner_id, page=page, page_size=page_size, owner_search=owner_search.strip()
    )


@router.get('/{application_id}')
@console_access()
async def detail(
    application_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> ApplicationGovernanceDetail:
    return await container.application_governance.detail(session, principal, application_id)


@router.patch('/{application_id}/state')
@console_access()
async def state(
    application_id: UUID,
    body: ApplicationGovernanceState,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> ApplicationGovernanceInfo:
    async with session.begin():
        result = await container.applications.governance_state(
            session, principal, application_id, enabled=body.enabled, expected_version=body.expected_version
        )
        await container.operations.record(
            session,
            principal=principal,
            action='applications.platform_state',
            resource_type='applications',
            resource_id=str(application_id),
            message='应用平台状态已调整',
        )
        return result


@router.patch('/{application_id}/resource-quota')
@console_access()
async def quota(
    application_id: UUID,
    body: ResourceQuotaRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> dict[str, int]:
    async with session.begin():
        version = await container.resource_grants.configure_governance_quota(
            session,
            principal,
            application_id,
            file_limit=body.source_file_limit,
            byte_limit=body.source_byte_limit,
            expected_version=body.expected_version,
        )
        await container.operations.record(
            session,
            principal=principal,
            action='applications.resource_quota',
            resource_type='applications',
            resource_id=str(application_id),
            message='应用资源额度已调整',
        )
        return {'version': version}
