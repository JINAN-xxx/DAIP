from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Request

from daip.api.common.platform_access import authorize_console_route, console_access
from daip.shared.errors import AppError
from daip.shared.principal import Principal


def test_policy_follows_endpoint_and_requires_its_capability() -> None:
    @console_access('work:read')
    def workspace_list() -> None:
        pass

    workspace_list.__name__ = 'renamed'
    request = Request({'type': 'http', 'route': SimpleNamespace(endpoint=workspace_list)})
    member = Principal(uuid4(), 'member', False, frozenset({'platform:work:enabled', 'platform:work:read'}))
    authorize_console_route(request, member)
    with pytest.raises(AppError, match='当前账号没有此操作权限') as error:
        authorize_console_route(request, Principal(uuid4(), 'another-member', False))
    assert error.value.code == 'forbidden'


def test_missing_declaration_denies_access_even_to_admin() -> None:
    request = Request({'type': 'http', 'route': SimpleNamespace(endpoint=lambda: None)})
    with pytest.raises(AppError, match='该操作尚未配置权限') as error:
        authorize_console_route(request, Principal(uuid4(), 'admin', True))
    assert error.value.code == 'platform_policy_missing'
