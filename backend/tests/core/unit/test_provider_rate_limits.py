from collections.abc import Iterator

import httpx
import httpx2
import pytest
from openai import APIStatusError

from daip.modules.models.adapters.catalog import _read
from daip.modules.models.adapters.errors import provider_error
from daip.modules.models.contracts import ModelMessage, ProviderError
from daip.shared.errors import AppError
from tests.core.unit.test_provider_diagnostics import mock_transport, provider

PRIVATE_DETAIL = 'private-provider-message-header-url-credential'
GENERIC_FAILURE_MESSAGE = '模型调用失败，请稍后重试。'
LIMIT_MESSAGE = '模型服务商限制了本次请求（HTTP 429）。请稍后重试，若持续出现，请联系管理员核对限流和配额。'
METRICS = {
    'RPM': '每分钟请求数',
    'RPH': '每小时请求数',
    'RPD': '每日请求数',
    'TPM': '每分钟 Token 数',
    'TPD': '每日 Token 数',
    'IPM': '每分钟图片数',
    'IPD': '每日图片数',
}


def status_error(body: object, *, status: int = 429, url: str = 'https://provider.invalid/v1') -> APIStatusError:
    response = httpx2.Response(status, request=httpx2.Request('POST', url))
    return APIStatusError(PRIVATE_DETAIL, response=response, body=body)


@pytest.mark.parametrize('metric', METRICS)
@pytest.mark.parametrize('nested', [False, True])
def test_documented_rate_limit_markers_become_safe_categories(metric: str, nested: bool) -> None:
    message = f'{PRIVATE_DETAIL}. Details:{metric} limit reached.'
    body = {'error': {'message': message}} if nested else {'message': message}
    result = provider_error(status_error(body))
    assert result.rate_limit_metric == metric.lower()
    assert METRICS[metric] in result.message
    assert result.status_code == 429
    assert result.code == 'provider_rate_limited' and result.definitive_rejection
    assert result.upstream_status == 429
    assert PRIVATE_DETAIL not in result.message and PRIVATE_DETAIL not in repr(vars(result))


@pytest.mark.parametrize(
    'body',
    [
        None,
        PRIVATE_DETAIL,
        {'message': PRIVATE_DETAIL},
        {'message': {'Details': 'TPM limit reached'}},
        {'message': 'TPM'},
        {'message': 'Details:TPM limit reached eventually'},
        {'message': 'Details:TPM limit reached. Details:RPM limit reached.'},
        {'message': 'Details:TPM limit reached.', 'error': {'message': 'Details:RPM limit reached.'}},
    ],
)
def test_unknown_or_ambiguous_body_keeps_generic_limit_message(body: object) -> None:
    result = provider_error(status_error(body))
    assert result.rate_limit_metric == 'unknown'
    assert result.message == LIMIT_MESSAGE
    assert PRIVATE_DETAIL not in repr(vars(result))


@pytest.mark.parametrize(
    ('host', 'status', 'body', 'expected'),
    [
        ('ws-qa.cn-beijing.maas.aliyuncs.com', 400, {'code': 'Arrearage'}, 'account_overdue'),
        ('dashscope.aliyuncs.com', 403, {'type': 'Arrearage'}, 'account_overdue'),
        ('dashscope-intl.aliyuncs.com', 403, {'code': 'AllocationQuota.FreeTierOnly'}, 'quota_exhausted'),
        ('api.deepseek.com', 402, {}, 'insufficient_balance'),
        (
            'zhenze-huhehaote.cmecloud.cn',
            429,
            {'message': '该 API Key 本月 Token 配额已用尽。'},
            'monthly_quota_exhausted',
        ),
        ('provider.invalid', 429, {'code': 'insufficient_quota'}, 'quota_exhausted'),
        ('provider.invalid', 429, {'type': 'insufficient_quota'}, 'quota_exhausted'),
    ],
)
@pytest.mark.parametrize('nested', [True, False])
def test_billing_signals_precede_status_and_are_redacted(
    host: str, status: int, body: dict, expected: str, nested: bool
) -> None:
    details = {**body, 'private': PRIVATE_DETAIL}
    payload = {'error': details} if nested else details
    url = f'https://{host}/v1/chat/completions'
    response = httpx.Response(status, json=payload, request=httpx.Request('POST', url))
    for exc in (
        status_error(payload, status=status, url=url),
        httpx.HTTPStatusError(PRIVATE_DETAIL, request=response.request, response=response),
    ):
        error = provider_error(exc)
        assert error.reason == expected and error.definitive_rejection
        assert error.code == ('provider_quota_exhausted' if 'quota' in expected else 'provider_insufficient_balance')
        assert error.status_code == 502 and error.rate_limit_metric == 'unknown'
        assert PRIVATE_DETAIL not in repr(vars(error)) and host not in error.message


@pytest.mark.parametrize(
    ('host', 'status', 'body'),
    [
        ('maas.aliyuncs.com.invalid', 400, {'code': 'Arrearage'}),
        ('badmaas.aliyuncs.com', 400, {'code': 'Arrearage'}),
        ('dashscope.aliyuncs.com', 400, {'code': 'Arrearage', 'error': {'code': 'InvalidParameter'}}),
        ('dashscope.aliyuncs.com', 400, {'message': 'Arrearage'}),
        ('dashscope.aliyuncs.com', 500, {'code': 'Arrearage'}),
        ('provider.invalid', 402, {}),
        ('open.bigmodel.cn', 429, {'type': '1113'}),
        ('provider.invalid', 429, {'message': '该 API Key 本月 Token 配额已用尽。'}),
        ('zhenze-huhehaote.cmecloud.cn', 429, {'message': '该 API Key 本月 Token 配额已用尽。' + PRIVATE_DETAIL}),
        (
            'zhenze-huhehaote.cmecloud.cn',
            429,
            {'message': '该 API Key 本月 Token 配额已用尽。', 'error': {'message': 'busy'}},
        ),
        ('provider.invalid', 429, {'code': ['insufficient_quota']}),
    ],
)
def test_ambiguous_signal_does_not_claim_billing_failure(host: str, status: int, body: dict) -> None:
    error = provider_error(status_error(body, status=status, url=f'https://{host}/v1'))
    assert error.reason == 'http_error'
    assert error.message == (LIMIT_MESSAGE if status == 429 else GENERIC_FAILURE_MESSAGE)


@pytest.mark.parametrize(
    ('status', 'body', 'code'),
    [
        (400, {'code': 'Arrearage'}, 'provider_insufficient_balance'),
        (429, {'error': {'code': 'insufficient_quota'}}, 'provider_quota_exhausted'),
        (429, {'message': PRIVATE_DETAIL}, 'model_validation_rate_limited'),
        (429, {'code': 'insufficient_quota', 'message': 'x' * 20000}, 'model_validation_rate_limited'),
    ],
)
async def test_catalog_billing_errors_are_bounded_and_safe(status: int, body: dict, code: str) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(AppError) as caught:
            await _read(client, 'https://dashscope.aliyuncs.com/compatible-mode/v1/models')
    assert caught.value.code == code
    assert PRIVATE_DETAIL not in caught.value.message


def test_rate_limit_category_cannot_be_injected_or_used_for_other_statuses() -> None:
    result = ProviderError(upstream_status=429, rate_limit_metric=PRIVATE_DETAIL)
    assert result.rate_limit_metric == 'unknown' and result.message == LIMIT_MESSAGE
    other = provider_error(status_error({'message': 'Details:TPM limit reached.'}, status=503))
    assert other.rate_limit_metric == 'unknown' and other.message == GENERIC_FAILURE_MESSAGE
    assert not other.definitive_rejection


async def test_chat_adapter_translates_nested_rate_limit_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = mock_transport(
        monkeypatch,
        lambda _: httpx2.Response(429, json={'error': {'message': PRIVATE_DETAIL + '. Details:TPM limit reached.'}}),
    )
    with pytest.raises(ProviderError) as caught:
        _ = [chunk async for chunk in provider().stream((ModelMessage('user', PRIVATE_DETAIL),))]
    assert caught.value.rate_limit_metric == 'tpm' and len(requests) == 1
    assert caught.value.code == 'provider_rate_limited' and caught.value.definitive_rejection
    assert PRIVATE_DETAIL not in str(caught.value)


@pytest.mark.parametrize(
    'body',
    [{'message': 'Details:RPM limit reached.'}, {'error': {'message': 'Details:RPM limit reached.'}}, PRIVATE_DETAIL],
)
def test_httpx_rate_limit_uses_only_existing_response_body(body: object) -> None:
    response = httpx.Response(429, json=body, request=httpx.Request('POST', 'https://provider.invalid/v1'))
    result = provider_error(httpx.HTTPStatusError(PRIVATE_DETAIL, request=response.request, response=response))
    assert result.rate_limit_metric == ('rpm' if isinstance(body, dict) else 'unknown')
    assert result.definitive_rejection and result.code == 'provider_rate_limited'
    assert PRIVATE_DETAIL not in repr(vars(result))


def test_unread_httpx_error_body_does_not_trigger_io() -> None:
    def unread_body() -> Iterator[bytes]:
        raise AssertionError('Error classification must not read the response stream')
        yield b''

    response = httpx.Response(429, content=unread_body(), request=httpx.Request('POST', 'https://provider.invalid/v1'))
    result = provider_error(httpx.HTTPStatusError(PRIVATE_DETAIL, request=response.request, response=response))
    assert result.rate_limit_metric == 'unknown' and result.message == LIMIT_MESSAGE


def test_deeply_nested_httpx_error_body_preserves_definitive_rejection() -> None:
    response = httpx.Response(
        429,
        content='[' * 10_000 + '0' + ']' * 10_000,
        request=httpx.Request('POST', 'https://provider.invalid/v1'),
    )
    result = provider_error(httpx.HTTPStatusError(PRIVATE_DETAIL, request=response.request, response=response))
    assert result.code == 'provider_rate_limited' and result.definitive_rejection
    assert result.upstream_status == 429 and result.upstream_error_type == 'HTTPStatusError'
    assert result.rate_limit_metric == 'unknown' and result.message == LIMIT_MESSAGE
    assert PRIVATE_DETAIL not in repr(vars(result))


@pytest.mark.parametrize('code', ['1113', 1113])
@pytest.mark.parametrize('nested', [False, True])
def test_zhipu_balance_error_is_distinct_from_rate_limiting(code: str | int, nested: bool) -> None:
    body = {'code': code, 'message': PRIVATE_DETAIL + '. Details:TPM limit reached.'}
    if nested:
        body = {'error': body}
    result = provider_error(status_error(body, url='https://open.bigmodel.cn/api/paas/v4/chat/completions'))
    assert result.reason == 'insufficient_balance'
    assert result.code == 'provider_insufficient_balance' and result.definitive_rejection
    assert result.rate_limit_metric == 'unknown' and result.upstream_status == 429
    assert result.message == '上游模型服务余额不足，请联系管理员处理。'
    assert PRIVATE_DETAIL not in repr(vars(result))


@pytest.mark.parametrize(
    'url,body',
    [
        ('https://provider.invalid/v1', {'error': {'code': '1113'}}),
        ('https://open.bigmodel.cn.attacker.invalid/v1', {'error': {'code': '1113'}}),
        ('https://open.bigmodel.cn/api/paas/v4', {'error': {'code': '1302'}}),
        ('https://open.bigmodel.cn/api/paas/v4', {'error': {'code': '1113-private'}}),
        ('https://open.bigmodel.cn/api/paas/v4', {'code': '1302', 'error': {'code': '1113'}}),
    ],
)
def test_vendor_code_is_not_guessed_on_unknown_or_conflicting_responses(url: str, body: dict) -> None:
    result = provider_error(status_error(body, url=url))
    assert result.reason == 'http_error' and result.message == LIMIT_MESSAGE


async def test_real_sdk_zhipu_balance_response_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    from daip.modules.models.adapters.openai_chat import OpenAIChatProvider

    requests = mock_transport(
        monkeypatch, lambda _: httpx2.Response(429, json={'error': {'code': '1113', 'message': PRIVATE_DETAIL}})
    )
    model = OpenAIChatProvider(
        base_url='https://open.bigmodel.cn/api/paas/v4',
        api_key=PRIVATE_DETAIL,
        model='glm-5.3',
        max_output_tokens=32,
        timeout_seconds=2,
    )
    with pytest.raises(ProviderError) as caught:
        _ = [chunk async for chunk in model.stream((ModelMessage('user', 'Hello'),))]
    assert caught.value.reason == 'insufficient_balance'
    assert caught.value.definitive_rejection and len(requests) == 1
    assert PRIVATE_DETAIL not in str(caught.value)
