from datetime import datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from daip.modules.identity.idm_source import parse_directory
from daip.modules.identity.idm_sync import BEIJING, next_batch
from daip.modules.identity.sso_orm import SsoPolicy
from daip.modules.identity.sso_protocol import SsoConfig, destination, profile_uid
from daip.shared.errors import AppError


@pytest.mark.parametrize(
    'path',
    [
        '//other.example',
        'https://other.example/',
        '/login',
        '/api/auth/login',
        '/a/../login',
        '/a\\b',
        '/%2fexample',
        '/%252fexample',
        '/a\nb',
    ],
)
def test_only_app_pages_are_return_destinations(path: str) -> None:
    assert destination(path) == '/'


def test_profile_identity_is_only_the_employee_number() -> None:
    assert destination('/profile?a=1#team') == '/profile?a=1#team'
    assert profile_uid({'attributes': {'uid': '0009'}}) == '0009'
    assert profile_uid({'id': 'other', 'attributes': [{'uid': '0009'}, {'userId': 'other'}]}) == '0009'
    for profile in (
        {'id': '0009'},
        {'attributes': [{'uid': '0001'}, {'uid': '0009'}]},
        {'attributes': {'userId': '0009'}},
    ):
        with pytest.raises(AppError, match='唯一工号'):
            profile_uid(profile)


@pytest.mark.parametrize(
    'options',
    [{'origin': 'https://daip.example/admin'}, {'siam': 'http://id.example'}, {'idm': 'https://id.example?demo=true'}],
)
def test_reject_invalid_service_addresses(options: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SsoConfig(**options)


def test_periods_in_beijing_and_serial_schedule() -> None:
    start = datetime(2026, 12, 1, 9, 0, tzinfo=BEIJING)
    policy = SsoPolicy(auto_sync=False, pending=False)
    assert next_batch(policy, start) is None
    policy.auto_sync = True
    assert next_batch(policy, start) == 'full'
    policy.started_at = start
    assert next_batch(policy, start + timedelta(minutes=1)) is None
    policy.cursor_at = policy.full_at = start
    policy.finished_at = start + timedelta(minutes=2)
    assert next_batch(policy, start + timedelta(minutes=11)) is None
    assert next_batch(policy, start + timedelta(minutes=12)) == 'incremental'
    night = start.replace(hour=22)
    assert next_batch(policy, night) == 'full'
    policy.full_at = night
    assert next_batch(policy, night + timedelta(hours=5)) is None
    assert next_batch(policy, night + timedelta(hours=7)) == 'incremental'
    policy.pending = True
    assert next_batch(policy, night + timedelta(hours=5)) == 'full'


def test_idm_failure_and_malformed_results_never_become_an_empty_import() -> None:
    for payload in (b'[{"success":false},{}]', b'{}', b'[{"orgs":[],"success":true},{"success":true,"users":[{}]}]'):
        with pytest.raises(AppError):
            parse_directory(payload)
