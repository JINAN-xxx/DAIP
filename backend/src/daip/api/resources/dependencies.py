"""Bearer-only dependencies for resource adapters; required capability is server metadata."""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Annotated
from uuid import UUID

from fastapi import Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from daip.api.common.auth import bearer
from daip.api.common.dependencies import ContainerDependency, SessionDependency
from daip.application.access import CallerContext
from daip.modules.developer.public import Scope
from daip.shared.platform_permissions import require_capability

resource_bearer = HTTPBearer(scheme_name='ResourceBearer', auto_error=False)


def resource_caller(
    scope: Scope | None,
    *,
    capability: tuple[str, str] | None = None,
    any_permissions: tuple[str, ...] = (),
) -> Callable[..., Awaitable[CallerContext]]:
    async def dependency(
        request: Request,
        container: ContainerDependency,
        session: SessionDependency,
        _security: Annotated[HTTPAuthorizationCredentials | None, Security(resource_bearer)] = None,
    ) -> CallerContext:
        token = bearer(request)
        # Commit the resource bucket independently so a downstream 4xx/rollback still counts.
        async with container.database.sessions.begin() as admission:
            identity = await container.keys.authenticate(admission, token, lock=True)
            request.state.public_resource_identity = identity
            await container.resource_limits.consume(admission, identity)
        async with container.database.sessions() as authorization:
            if scope is None:
                identity = await container.keys.authenticate(authorization, token, lock=False)
                principal = await container.identity.principal_for_user(authorization, identity.owner_id)
                caller = CallerContext('key', principal, identity)
            else:
                caller = await container.resource_access.bearer(authorization, token, scope=scope, lock=False)
            if capability is not None:
                require_capability(caller.principal, *capability)
            if any_permissions:
                caller.principal.require_any_permission(*any_permissions)
            request_id = request.scope.get('state', {}).get('resource_request_id')
            return replace(caller, request_id=UUID(request_id)) if request_id else caller

    return dependency
