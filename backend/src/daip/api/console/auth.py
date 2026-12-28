from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from daip.api.common.dependencies import (
    COOKIE_NAME,
    ContainerDependency,
    PrincipalDependency,
    SessionDependency,
)
from daip.api.common.platform_access import console_access
from daip.bootstrap.container import Container
from daip.infrastructure.login_limits import CLIENT_IP_HEADER, login_source
from daip.modules.identity.public import PasswordChange, ProfileInfo, ProfilePatch
from daip.shared.errors import AppError
from daip.shared.principal import Principal

router = APIRouter(prefix='/api/auth', tags=['identity'])


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(min_length=1, max_length=80)
    password: SecretStr = Field(min_length=1, max_length=1024)


class UserResponse(BaseModel):
    id: UUID
    username: str
    display_name: str
    is_admin: bool
    permissions: list[str] = Field(default_factory=list)

    @classmethod
    def from_principal(cls, principal: Principal) -> 'UserResponse':
        return cls(
            id=principal.id,
            username=principal.username,
            display_name=principal.display_name,
            is_admin=principal.is_admin,
            permissions=sorted(principal.permissions),
        )


class LoginResponse(BaseModel):
    user: UserResponse


@router.post('/login')
async def login(
    body: LoginRequest, response: Response, request: Request, container: ContainerDependency, session: SessionDependency
) -> LoginResponse:
    source = login_source(
        request.client.host if request.client else 'unknown',
        request.headers.getlist(CLIENT_IP_HEADER),
        container.settings.trusted_login_proxy_ips,
    )
    await container.login_limits.consume(body.username, source)
    try:
        async with session.begin():
            principal, token = await container.identity.login(
                session, username=body.username, password=body.password.get_secret_value()
            )
            await container.operations.record(
                session, principal=principal, action='login', kind='login', message='登录成功'
            )
    except AppError:
        async with session.begin():
            await container.operations.record(
                session,
                principal=None,
                username=body.username,
                action='login',
                kind='login',
                outcome='failed',
                message='登录验证失败',
            )
        raise
    set_session_cookie(response, container, token)
    return LoginResponse(user=UserResponse.from_principal(principal))


def set_session_cookie(response: Response, container: Container, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        secure=container.settings.cookie_secure,
        samesite='strict',
        max_age=container.settings.session_ttl_seconds,
        path='/api',
    )


@router.get('/me')
@console_access()
async def me(response: Response, principal: PrincipalDependency) -> UserResponse:
    response.headers['Cache-Control'] = 'private, no-store'
    return UserResponse.from_principal(principal)


@router.get('/profile')
@console_access()
async def profile(
    principal: PrincipalDependency, container: ContainerDependency, session: SessionDependency
) -> ProfileInfo:
    async with session.begin():
        return await container.identity.profile(session, user_id=principal.id)


@router.patch('/profile')
@console_access()
async def update_profile(
    body: ProfilePatch,
    principal: PrincipalDependency,
    container: ContainerDependency,
    session: SessionDependency,
) -> ProfileInfo:
    async with session.begin():
        result = await container.identity.update_profile(session, user_id=principal.id, body=body)
        await container.operations.record(
            session,
            principal=principal,
            action='profile.update',
            resource_type='user',
            resource_id=str(principal.id),
            message='已更新本人资料',
        )
    return result


@router.post('/password', status_code=204)
@console_access()
async def change_password(
    body: PasswordChange,
    principal: PrincipalDependency,
    container: ContainerDependency,
    session: SessionDependency,
) -> Response:
    async with session.begin():
        await container.identity.change_password(session, user_id=principal.id, body=body)
        await container.operations.record(
            session,
            principal=principal,
            action='profile.change_password',
            resource_type='user',
            resource_id=str(principal.id),
            message='已更新本人登录凭据并撤销会话',
        )
    response = Response(status_code=204)
    response.delete_cookie(
        COOKIE_NAME, path='/api', secure=container.settings.cookie_secure, httponly=True, samesite='strict'
    )
    return response


@router.post('/logout', status_code=204)
async def logout(request: Request, container: ContainerDependency, session: SessionDependency) -> Response:
    async with session.begin():
        token = request.cookies.get(COOKIE_NAME)
        via_sso = await container.identity.via_sso(session, token)
        await container.identity.logout(session, token)
    response = Response(status_code=204)
    if via_sso and container.siam.config.ready:
        response.headers['X-DAIP-Logout'] = container.siam.config.logout
    response.delete_cookie(
        COOKIE_NAME, path='/api', secure=container.settings.cookie_secure, httponly=True, samesite='strict'
    )
    return response
