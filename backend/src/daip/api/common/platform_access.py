"""Platform access declared alongside each authenticated console route."""

from collections.abc import Callable
from typing import Any, TypeVar, cast

from fastapi import Request

from daip.shared.errors import AppError
from daip.shared.platform_permissions import require_capability
from daip.shared.principal import Principal

Endpoint = TypeVar('Endpoint', bound=Callable[..., Any])
ConsolePolicy = Callable[[Principal], None]


def console_access(
    *capabilities: str,
    permission: str | None = None,
    any_permissions: tuple[str, ...] = (),
    check: ConsolePolicy | None = None,
) -> Callable[[Endpoint], Endpoint]:
    """Attach permission checks without wrapping or changing the route signature.

    An empty declaration delegates the operation check to the endpoint or domain service.
    """
    required = [capability.split(':', 1) for capability in capabilities]

    def authorize(principal: Principal) -> None:
        for module, action in required:
            require_capability(principal, module, action)
        if permission is not None:
            principal.require_permission(permission)
        if any_permissions:
            principal.require_any_permission(*any_permissions)
        if check is not None:
            check(principal)

    def decorate(endpoint: Endpoint) -> Endpoint:
        endpoint.console_policy = authorize  # type: ignore[attr-defined]
        return endpoint

    return decorate


def require_admin_reader(principal: Principal) -> None:
    if not principal.is_admin and not any(
        code.startswith('system:') and code.endswith(':read') for code in principal.permissions
    ):
        raise AppError('forbidden', '需要后台管理权限', 403)


def authorize_console_route(request: Request, principal: Principal) -> None:
    endpoint = getattr(request.scope.get('route'), 'endpoint', None)
    policy = cast('ConsolePolicy | None', getattr(endpoint, 'console_policy', None))
    if policy is None:
        raise AppError('platform_policy_missing', '该操作尚未配置权限', 403)
    policy(principal)
