"""Browser SSO and super-administrator directory management."""

from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import RedirectResponse

from daip.api.common.dependencies import COOKIE_NAME, ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.platform_access import console_access
from daip.api.console.auth import set_session_cookie
from daip.infrastructure.login_limits import CLIENT_IP_HEADER, login_source
from daip.modules.identity.public import SSO_CALLBACK, SSO_FLOW_SECONDS, BindingChange, PolicyChange
from daip.shared.errors import AppError
from daip.shared.principal import Principal

router = APIRouter(tags=['identity'])
HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
FLOW_COOKIE = 'daip_sso_flow'


@router.get('/api/auth/sso/options')
async def options(container: ContainerDependency, session: SessionDependency, response: Response) -> dict[str, str]:
    response.headers.update(HEADERS)
    async with session.begin():
        return {'mode': await container.sso.mode(session)}


def _failure(message: str, target: str = '/') -> RedirectResponse:
    return RedirectResponse(
        '/login?' + urlencode({'reason': message, 'redirect': target}), status_code=303, headers=HEADERS
    )


@router.get('/api/auth/sso/start')
async def start(
    request: Request, container: ContainerDependency, session: SessionDependency, redirect: str = '/'
) -> RedirectResponse:
    try:
        async with session.begin():
            await container.sso.require_enabled(session)
        source = login_source(
            request.client.host if request.client else 'unknown',
            request.headers.getlist(CLIENT_IP_HEADER),
            container.settings.trusted_login_proxy_ips,
        )
        await container.login_limits.consume_sso(source)
        url, browser = await container.siam.begin(redirect)
    except AppError as exc:
        return _failure(exc.message)
    response = RedirectResponse(url, status_code=303, headers=HEADERS)
    response.set_cookie(
        FLOW_COOKIE, browser, path=SSO_CALLBACK, secure=True, httponly=True, samesite='lax', max_age=SSO_FLOW_SECONDS
    )
    return response


@router.get(SSO_CALLBACK)
async def callback(request: Request, container: ContainerDependency, session: SessionDependency) -> RedirectResponse:
    target = '/'
    try:
        async with session.begin():
            await container.sso.require_enabled(session)
        query = request.query_params
        state = query.get('state', '') if len(query.getlist('state')) == 1 else ''
        target = await container.siam.consume(state, request.cookies.get(FLOW_COOKIE, ''))
        code = query.get('code', '') if len(query.getlist('code')) == 1 and 'error' not in query else ''
        uid = await container.siam.exchange(code)
        async with session.begin():
            principal, token = await container.identity.sso_login(session, uid)
            await container.identity.logout(session, request.cookies.get(COOKIE_NAME))
            await container.operations.record(
                session, principal=principal, action='sso.login', kind='login', message='综管登录成功'
            )
    except AppError as exc:
        async with session.begin():
            await container.operations.record(
                session, principal=None, action='sso.login', kind='login', outcome='failed', message=exc.message
            )
        response = _failure(exc.message, target)
    else:
        response = RedirectResponse(target, status_code=303, headers=HEADERS)
        set_session_cookie(response, container, token)
    response.delete_cookie(FLOW_COOKIE, path=SSO_CALLBACK, secure=True, httponly=True, samesite='lax')
    return response


@router.get('/api/admin/sso')
@console_access(check=Principal.require_admin)
async def overview(
    container: ContainerDependency, session: SessionDependency, principal: PrincipalDependency
) -> dict[str, Any]:
    async with session.begin():
        return await container.sso.overview(session)


@router.put('/api/admin/sso', status_code=204)
@console_access(check=Principal.require_admin)
async def configure(
    body: PolicyChange,
    request: Request,
    container: ContainerDependency,
    session: SessionDependency,
    principal: PrincipalDependency,
) -> Response:
    async with session.begin():
        via_sso = await container.identity.via_sso(session, request.cookies.get(COOKIE_NAME))
        await container.sso.configure(session, body, via_sso=via_sso)
        await container.operations.record(
            session,
            principal=principal,
            action='sso.configure',
            message=f'认证模式 {body.mode}，自动同步 {body.auto_sync}',
        )
    return Response(status_code=204)


@router.post('/api/admin/sso/sync', status_code=202)
@console_access(check=Principal.require_admin)
async def sync(
    container: ContainerDependency, session: SessionDependency, principal: PrincipalDependency
) -> dict[str, bool]:
    async with session.begin():
        await container.sso.request_sync(session)
        await container.operations.record(session, principal=principal, action='sso.sync', message='已请求全量同步')
    return {'pending': True}


@router.get('/api/admin/sso/employees')
@console_access(check=Principal.require_admin)
async def employees(
    container: ContainerDependency,
    session: SessionDependency,
    principal: PrincipalDependency,
    search: Annotated[str, Query(max_length=100)] = '',
    page: Annotated[int, Query(ge=1, le=1000000)] = 1,
) -> dict[str, Any]:
    async with session.begin():
        return await container.sso.directory(session, search, page)


@router.put('/api/admin/sso/binding', status_code=204)
@console_access(check=Principal.require_admin)
async def bind(
    body: BindingChange, container: ContainerDependency, session: SessionDependency, principal: PrincipalDependency
) -> Response:
    async with session.begin():
        identifier = await container.sso.bind(session, body)
        await container.operations.record(
            session,
            principal=principal,
            action='sso.bind' if body.user_id else 'sso.unbind',
            resource_type='users',
            resource_id=str(identifier),
            message='更新工号绑定并撤销该账号会话',
        )
    return Response(status_code=204)
