"""SIAM V5 authorization code flow. Provider credentials stay inside the server."""

import asyncio
import hashlib
import json
import re
import secrets
from http import HTTPStatus
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import httpx
from pydantic import BaseModel, SecretStr, field_validator
from redis.exceptions import RedisError

from daip.shared.errors import AppError

if TYPE_CHECKING:
    from collections.abc import Callable

    from redis.asyncio import Redis

FLOW_SECONDS = 300
CALLBACK = '/api/auth/sso/callback'
MAX_RESPONSE = 65536
MAX_DESTINATION = 2048
MAX_CODE = 2048
UID = re.compile(r'[a-zA-Z0-9_.@-]{1,50}')


class SsoConfig(BaseModel):
    origin: str = ''
    siam: str = ''
    client_id: str = ''
    secret: SecretStr = SecretStr('')
    idm: str = ''
    force_local: bool = False
    secure_cookie: bool = True

    @field_validator('siam', 'origin', 'idm')
    @classmethod
    def https_url(cls, value: str) -> str:
        if not value:
            return ''
        url = urlsplit(value)
        if (
            url.scheme != 'https'
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or '\\' in value
            or any(c.isspace() or not c.isprintable() for c in value)
        ):
            raise ValueError('SSO requires a trusted HTTPS address')
        return value.rstrip('/')

    @field_validator('origin')
    @classmethod
    def site_origin(cls, value: str) -> str:
        if urlsplit(value).path:
            raise ValueError('SSO origin cannot include a path')
        return value

    @property
    def ready(self) -> bool:
        return bool(
            self.secure_cookie and self.origin and self.siam and self.client_id and self.secret.get_secret_value()
        )

    @property
    def sync_ready(self) -> bool:
        return bool(self.idm and self.client_id and self.secret.get_secret_value())

    @property
    def callback(self) -> str:
        return self.origin + CALLBACK

    @property
    def logout(self) -> str:
        return self.siam + '/logout?' + urlencode({'service': self.origin + '/login'})


def destination(value: str) -> str:
    if len(value) > MAX_DESTINATION:
        return '/'
    decoded = value
    for _ in range(4):
        if (
            not decoded.startswith('/')
            or decoded.startswith('//')
            or '\\' in decoded
            or any(not c.isprintable() for c in decoded)
        ):
            return '/'
        path = urlsplit(decoded).path
        parts = path.split('/')
        if '..' in parts or '.' in parts or parts[1].lower() in {'login', 'api', 'v1', 'docs', 'openapi.json', 'redoc'}:
            return '/'
        expanded = unquote(decoded)
        if expanded == decoded:
            return value
        decoded = expanded
    return '/'


def profile_uid(payload: object) -> str:
    attributes = payload.get('attributes') if isinstance(payload, dict) else None
    entries = attributes if isinstance(attributes, list) else [attributes]
    values = [entry['uid'] for entry in entries if isinstance(entry, dict) and 'uid' in entry]
    if len(values) != 1 or not isinstance(values[0], str) or not UID.fullmatch(values[0]):
        raise AppError('sso_profile', '综管未返回有效的唯一工号，请联系管理员', 502)
    return str(values[0])


async def _get(transport: httpx.AsyncBaseTransport, url: str, params: dict[str, str]) -> str:
    # The V5 interface puts credentials in the query. Use the transport directly:
    # no client INFO request logs, redirect following, proxy discovery or shared cookies.
    request = httpx.Request('GET', url, params=params, headers={'Accept-Encoding': 'identity'})
    response = await transport.handle_async_request(request)
    try:
        if response.status_code != HTTPStatus.OK:
            raise ValueError('Bad provider response')
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > MAX_RESPONSE:
                raise ValueError('Response too large')
            data.extend(chunk)
        return data.decode()
    finally:
        await response.aclose()


class Siam:
    def __init__(self, config: SsoConfig, redis: 'Redis', namespace: str) -> None:
        self.config, self.redis, self.namespace = config, redis, namespace
        self.transport: Callable[[], httpx.AsyncBaseTransport] = lambda: httpx.AsyncHTTPTransport(trust_env=False)

    def key(self, state: str, browser: str) -> str:
        digest = hashlib.sha256(f'{state}:{browser}'.encode()).hexdigest()
        return f'{self.namespace}:sso:{digest}'

    async def begin(self, target: str) -> tuple[str, str]:
        state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        try:
            await self.redis.set(self.key(state, browser), destination(target), ex=FLOW_SECONDS)
        except RedisError:
            raise AppError('sso_unavailable', '登录服务暂时不可用，请稍后重试', 503) from None
        params = {
            'client_id': self.config.client_id,
            'redirect_uri': self.config.callback,
            'response_type': 'code',
            'state': state,
        }
        return self.config.siam + '/oauth2.0/authorize?' + urlencode(params), browser

    async def consume(self, state: str, browser: str) -> str:
        try:
            target = await self.redis.getdel(self.key(state, browser)) if state and browser else None
        except RedisError:
            raise AppError('sso_unavailable', '登录服务暂时不可用，请稍后重试', 503) from None
        if not isinstance(target, str):
            raise AppError('sso_state', '登录请求已失效，请重新发起综管登录', 400)
        return destination(target)

    async def exchange(self, code: str) -> str:
        if not code or len(code) > MAX_CODE:
            raise AppError('sso_cancelled', '综管未完成授权，请重新登录', 400)
        base = self.config.siam + '/oauth2.0/'
        params = {
            'code': code,
            'grant_type': 'authorization_code',
            'client_id': self.config.client_id,
            'client_secret': self.config.secret.get_secret_value(),
            'redirect_uri': self.config.callback,
        }
        try:
            async with asyncio.timeout(8), self.transport() as transport:
                raw = await _get(transport, base + 'accessToken', params)
                if raw.lstrip().startswith('{'):
                    response = json.loads(raw)
                    token = response.get('access_token')
                else:
                    tokens = parse_qs(raw, keep_blank_values=True, max_num_fields=32).get('access_token', [])
                    token = tokens[0] if len(tokens) == 1 else None
                if not isinstance(token, str) or not token.strip():
                    raise ValueError('Missing access token')
                result = await _get(transport, base + 'profile', {'access_token': token})
                return profile_uid(json.loads(result))
        except (httpx.HTTPError, TimeoutError, ValueError, RecursionError):
            raise AppError('sso_provider', '综管认证暂时不可用，请重试或联系管理员', 502) from None
