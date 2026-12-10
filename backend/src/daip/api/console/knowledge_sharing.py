from uuid import UUID

from fastapi import APIRouter, Depends, Response

from daip.api.common.contracts import EmptyRequest
from daip.api.common.dependencies import ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.platform_access import console_access
from daip.modules.knowledge.public import (
    BaseAclInfo,
    CreatedInvitation,
    InvitationAccepted,
    InvitationCreate,
    InvitationInfo,
    InvitationPreview,
    InvitationToken,
    MemberMaintenance,
    MemberRemoval,
    SharingMember,
)


def private_response(response: Response) -> None:
    response.headers['Cache-Control'] = 'private, no-store'


router = APIRouter(prefix='/api/knowledge', tags=['Knowledge sharing'], dependencies=[Depends(private_response)])


@router.post('/bases/{base_id}/invitations', status_code=201)
@console_access('knowledge:share')
async def create(
    base_id: UUID,
    body: InvitationCreate,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> CreatedInvitation:
    async with session.begin():
        return await container.knowledge_sharing.create(session, principal, base_id, body)


@router.get('/bases/{base_id}/invitations')
@console_access('knowledge:share')
async def invitations(
    base_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[InvitationInfo]:
    async with session.begin():
        return await container.knowledge_sharing.invitations(session, principal, base_id)


@router.post('/bases/{base_id}/invitations/{invitation_id}/revoke')
@console_access('knowledge:share')
async def revoke(
    base_id: UUID,
    invitation_id: UUID,
    body: EmptyRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> InvitationInfo:
    async with session.begin():
        return await container.knowledge_sharing.revoke(session, principal, base_id, invitation_id)


@router.get('/bases/{base_id}/invitations/{invitation_id}/link')
@console_access('knowledge:share')
async def invitation_link(
    base_id: UUID,
    invitation_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> CreatedInvitation:
    async with session.begin():
        return await container.knowledge_sharing.link(session, principal, base_id, invitation_id)


@router.get('/bases/{base_id}/members')
@console_access('knowledge:share')
async def members(
    base_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[SharingMember]:
    async with session.begin():
        return await container.knowledge_sharing.members(session, principal, base_id)


@router.patch('/bases/{base_id}/members/{user_id}', status_code=204)
@console_access('knowledge:share')
async def maintenance(
    base_id: UUID,
    user_id: UUID,
    body: MemberMaintenance,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> Response:
    async with session.begin():
        await container.knowledge_sharing.set_maintenance(session, principal, base_id, user_id, body)
        await container.operations.record(
            session,
            principal=principal,
            action='knowledge.member.maintenance',
            resource_type='knowledge_base',
            resource_id=str(base_id),
            message=f'成员 {user_id} 维护权限：{"已开启" if body.can_maintain else "已关闭"}',
        )
    return Response(status_code=204)


@router.delete('/bases/{base_id}/members/{user_id}', status_code=204)
@console_access('knowledge:share')
async def remove(
    base_id: UUID,
    user_id: UUID,
    body: MemberRemoval,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> Response:
    async with session.begin():
        await container.knowledge_sharing.remove_member(session, principal, base_id, user_id, body)
    return Response(status_code=204)


@router.post('/invitations/preview')
@console_access('knowledge:read')
async def preview(
    body: InvitationToken, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> InvitationPreview:
    async with session.begin():
        return await container.knowledge_sharing.preview(session, principal, body.token)


@router.post('/invitations/accept')
@console_access('knowledge:read')
async def accept(
    body: InvitationToken, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> InvitationAccepted:
    async with session.begin():
        return await container.knowledge_sharing.accept(session, principal, body.token)


@router.post('/bases/{base_id}/sharing/cleanup')
@console_access('knowledge:share')
async def cleanup_legacy(
    base_id: UUID,
    body: MemberRemoval,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> BaseAclInfo:
    async with session.begin():
        return await container.knowledge_sharing.cleanup_legacy(session, principal, base_id, body)
