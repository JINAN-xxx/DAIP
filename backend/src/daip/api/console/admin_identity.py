"""Identity administration HTTP endpoints. Every write and audit share one transaction."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from daip.api.common.dependencies import COOKIE_NAME, ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.platform_access import console_access, require_admin_reader
from daip.modules.identity.public import AdminKind, PasswordReset, permission_catalog
from daip.shared.errors import AppError

router = APIRouter(prefix='/api/admin', tags=['admin-identity'])


@asynccontextmanager
async def _transaction(session: AsyncSession) -> AsyncIterator[None]:
    try:
        async with session.begin():
            yield
    except IntegrityError as exc:
        raise AppError('admin_write_conflict', '记录已存在或关联状态已变化，请刷新后重试', 409) from exc


@router.get('/permissions')
@console_access(check=require_admin_reader)
async def permissions(principal: PrincipalDependency) -> dict[str, Any]:
    require_admin_reader(principal)
    return {'items': permission_catalog()}


@router.get('/users/options')
@console_access(permission='system:users:read')
async def user_options(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> dict[str, Any]:
    return await container.admin_identity.user_options(session, principal)


@router.get('/users/{identifier}/effective-permissions')
@console_access(permission='system:users:read')
async def effective_permissions(
    identifier: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> dict[str, Any]:
    return await container.admin_identity.effective_permissions(session, principal, identifier)


@router.post('/users/{identifier}/password')
@console_access(permission='system:users:reset_password')
async def reset_password(
    identifier: UUID,
    body: PasswordReset,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> dict[str, Any]:
    async with _transaction(session):
        result = await container.admin_identity.reset_password(
            session,
            principal,
            identifier,
            body.password.get_secret_value(),
            expected_version=body.expected_version,
        )
        await container.operations.record(
            session,
            principal=principal,
            action='users.reset_password',
            resource_type='users',
            resource_id=str(identifier),
        )
        return result


@router.get('/sessions')
@console_access(permission='system:sessions:read')
async def sessions(
    request: Request,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    search: Annotated[str, Query(max_length=200)] = '',
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 20,
) -> dict[str, Any]:
    return await container.admin_identity.list_sessions(
        session,
        principal,
        current_token=request.cookies.get(COOKIE_NAME),
        search=search,
        page=page,
        page_size=page_size,
    )


@router.delete('/sessions/{identifier}', status_code=204)
@console_access(permission='system:sessions:revoke')
async def revoke_session(
    identifier: UUID,
    request: Request,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    expected_version: Annotated[int, Query(ge=1)],
) -> Response:
    async with _transaction(session):
        await container.admin_identity.revoke_session(
            session,
            principal,
            identifier,
            current_token=request.cookies.get(COOKIE_NAME),
            expected_version=expected_version,
        )
        await container.operations.record(
            session,
            principal=principal,
            action='sessions.revoke',
            resource_type='sessions',
            resource_id=str(identifier),
        )
    return Response(status_code=204)


def _resource_router(kind: AdminKind) -> APIRouter:
    resource = APIRouter(prefix=f'/{kind}')

    @resource.get('')
    @console_access(permission=f'system:{kind}:read')
    async def list_records(
        container: ContainerDependency,
        principal: PrincipalDependency,
        session: SessionDependency,
        search: Annotated[str, Query(max_length=200)] = '',
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=200)] = 20,
        is_active: bool | None = None,
    ) -> dict[str, Any]:
        return await container.admin_identity.list(
            session,
            principal,
            kind,
            search=search,
            page=page,
            page_size=page_size,
            is_active=is_active,
        )

    @resource.get('/{identifier}')
    @console_access(permission=f'system:{kind}:read')
    async def get_record(
        identifier: UUID,
        container: ContainerDependency,
        principal: PrincipalDependency,
        session: SessionDependency,
    ) -> dict[str, Any]:
        return await container.admin_identity.get(session, principal, kind, identifier)

    @resource.post('', status_code=201)
    @console_access(permission=f'system:{kind}:create')
    async def create_record(
        body: dict[str, Any],
        container: ContainerDependency,
        principal: PrincipalDependency,
        session: SessionDependency,
    ) -> dict[str, Any]:
        async with _transaction(session):
            result = await container.accounts.create(session, principal, kind, body)
            await container.operations.record(
                session,
                principal=principal,
                action=f'{kind}.create',
                resource_type=kind,
                resource_id=str(result['id']),
            )
            return result

    @resource.patch('/{identifier}')
    @console_access(
        any_permissions=tuple(f'system:{kind}:{action}' for action in ('update', 'toggle', 'assign_roles', 'grant'))
    )
    async def update_record(
        identifier: UUID,
        body: dict[str, Any],
        container: ContainerDependency,
        principal: PrincipalDependency,
        session: SessionDependency,
    ) -> dict[str, Any]:
        fields = dict(body)
        expected_version = fields.pop('expected_version', None)
        if not isinstance(expected_version, int) or isinstance(expected_version, bool) or expected_version < 1:
            raise AppError('expected_version_required', '更新需要有效的 expected_version', 422)
        async with _transaction(session):
            result = await container.admin_identity.update(
                session,
                principal,
                kind,
                identifier,
                fields,
                expected_version=expected_version,
            )
            await container.operations.record(
                session,
                principal=principal,
                action=f'{kind}.update',
                resource_type=kind,
                resource_id=str(identifier),
            )
            return result

    @resource.delete('/{identifier}', status_code=204)
    @console_access(permission=f'system:{kind}:delete')
    async def delete_record(
        identifier: UUID,
        container: ContainerDependency,
        principal: PrincipalDependency,
        session: SessionDependency,
        expected_version: Annotated[int, Query(ge=1)],
    ) -> Response:
        async with _transaction(session):
            await container.admin_identity.delete(
                session, principal, kind, identifier, expected_version=expected_version
            )
            await container.operations.record(
                session,
                principal=principal,
                action=f'{kind}.delete',
                resource_type=kind,
                resource_id=str(identifier),
            )
        return Response(status_code=204)

    return resource


for _kind in ('users', 'roles', 'departments'):
    router.include_router(_resource_router(_kind))
