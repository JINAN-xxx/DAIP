"""The optional V5 SDK runs in a bounded child process without inherited deployment credentials."""

import asyncio
import json
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, TypeAdapter, ValidationError, field_validator

from daip.shared.errors import AppError

if TYPE_CHECKING:
    from daip.modules.identity.sso_protocol import SsoConfig

MAX_RESPONSE = 64 * 1024 * 1024
SDK_COMMAND = (
    '/opt/idm/jdk/bin/java',
    '-Xmx384m',
    '-Dfile.encoding=UTF-8',
    '-cp',
    '/opt/idm/IDMSDK.jar',
    '/opt/idm/DaipIdm.java',
)


class DirectoryRecord(BaseModel):
    @field_validator('active', mode='before', check_fields=False)
    @classmethod
    def status(cls, value: object) -> bool:
        if str(value) not in {'0', '1'}:
            raise ValueError('Unknown IDM status')
        return str(value) == '1'

    @field_validator('name', mode='after', check_fields=False)
    @classmethod
    def valid_name(cls, value: str) -> str:
        if not value.strip() or not value.isprintable():
            raise ValueError('Invalid directory name')
        return value.strip()


class Organization(DirectoryRecord):
    key: str = Field(alias='orgId', min_length=1, max_length=50)
    name: str = Field(alias='orgName', min_length=1, max_length=100)
    parent: str | None = Field(alias='orgParentId', default=None, max_length=50)
    active: bool = Field(alias='orgStatus')
    order: int = Field(alias='orgOrder', ge=0, le=2147483647)


class Person(DirectoryRecord):
    key: str = Field(alias='userId', pattern=r'^[a-zA-Z0-9_.@-]{1,50}$')
    name: str = Field(alias='userCn', min_length=1, max_length=100)
    department: str | None = Field(alias='userOrgId', max_length=50)
    active: bool = Field(alias='userStatus')
    order: int = Field(alias='userOrder', ge=0, le=2147483647)


_ORGS = TypeAdapter(list[Organization])
_PEOPLE = TypeAdapter(list[Person])
Directory = tuple[list[Organization], list[Person]]


def _rows(response: Any, key: str) -> list[object]:
    if not isinstance(response, dict) or response.get('success') not in (True, 'true'):
        raise AppError('idm_response', '综管未返回成功结果，请核对接口地址和授权范围', 502)
    rows = response.get(key)
    if isinstance(rows, str):
        rows = json.loads(rows)
    if not isinstance(rows, list):
        raise ValueError('Invalid IDM list')
    return rows


def parse_directory(payload: bytes) -> Directory:
    try:
        organizations, people = json.loads(payload)
        orgs = _ORGS.validate_python(_rows(organizations, 'orgs'))
        users = _PEOPLE.validate_python(_rows(people, 'users'))
        if len({o.key for o in orgs}) != len(orgs) or len({u.key for u in users}) != len(users):
            raise AppError('idm_duplicates', '同步结果包含重复的组织编码或工号', 502)
        return orgs, users
    except (TypeError, ValueError, RecursionError, ValidationError):
        raise AppError('idm_invalid', '综管返回的组织或人员字段不符合 V5 规范', 502) from None


async def fetch_directory(config: 'SsoConfig', since: str) -> Directory:
    fields = (config.idm, config.client_id, config.secret.get_secret_value(), since)
    if not config.sync_ready or any('\n' in field or '\r' in field for field in fields):
        raise AppError('idm_config', '请核对组织同步部署配置', 503)
    try:
        process = await asyncio.create_subprocess_exec(
            *SDK_COMMAND,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={'LANG': 'C.UTF-8'},
            cwd='/tmp',
        )
    except OSError:
        raise AppError('idm_unavailable', 'Worker 未加载综管 JDK 或 SDK，请检查部署挂载', 503) from None
    try:
        async with asyncio.timeout(120):
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(('\n'.join(fields) + '\n').encode())
            process.stdin.close()
            data = bytearray()
            while chunk := await process.stdout.read(65536):
                data.extend(chunk)
                if len(data) > MAX_RESPONSE:
                    raise AppError('idm_size', '同步数据超出单批容量，请联系管理员调整同步范围', 502)
            if await process.wait() != 0:
                raise AppError('idm_failed', '组织同步失败，请检查 SDK、网络和综管授权', 502)
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    return await asyncio.to_thread(parse_directory, bytes(data))
