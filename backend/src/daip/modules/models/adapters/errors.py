"""Safe categories for provider exceptions; never retain their text or payloads."""

import re
from http import HTTPStatus
from typing import cast

import httpx
import httpx2
from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError

from daip.modules.models.contracts import (
    ProviderError,
    ProviderExceptionType,
    ProviderFailureReason,
    ProviderRateLimitMetric,
)

_EXCEPTION_CATEGORIES: tuple[tuple[type[Exception], ProviderFailureReason, ProviderExceptionType], ...] = (
    (APITimeoutError, 'timeout', 'APITimeoutError'),
    (APIConnectionError, 'transport_error', 'APIConnectionError'),
    (APIError, 'api_error', 'APIError'),
    (httpx.TimeoutException, 'timeout', 'TimeoutException'),
    (httpx.HTTPError, 'transport_error', 'HTTPError'),
    (TimeoutError, 'timeout', 'TimeoutError'),
    (ValueError, 'invalid_response', 'ValueError'),
    (KeyError, 'invalid_response', 'KeyError'),
)
_RATE_LIMIT_DETAIL = re.compile(r'(?:^|\s)Details:(RPM|RPH|RPD|TPM|TPD|IPM|IPD) limit reached\.?\s*\Z')
_MONTHLY_TOKEN_LIMIT = re.compile(r'该\s*API\s*Key\s*本月\s*Token\s*配额已用尽[。.]?', re.IGNORECASE)
_ALI_ENDPOINTS = frozenset(
    {'dashscope.aliyuncs.com', 'dashscope-intl.aliyuncs.com', 'dashscope-us.aliyuncs.com', 'maas.aliyuncs.com'}
)


def _error_code(parts: list[dict[str, object]]) -> str | None:
    """Read the SDK's flat or nested form. Conflicting codes cannot identify a billing problem."""
    codes = [part['code'] for part in parts if part.get('code') is not None]
    if not codes:
        codes = [part['type'] for part in parts if part.get('type') is not None]
    if any(type(code) not in (str, int) for code in codes) or len({str(code) for code in codes}) > 1:
        return None
    return str(codes[0]) if codes else ''


def _http_reason(host: str, status: int, body: object) -> ProviderFailureReason:
    """Match billing signals before interpreting a 400 as bad parameters or a 429 as throttling."""
    if status == HTTPStatus.PAYMENT_REQUIRED and host == 'api.deepseek.com':
        return 'insufficient_balance'
    if not isinstance(body, dict):
        return 'http_error'
    parts = [body]
    nested = body.get('error')
    if isinstance(nested, dict):
        parts.append(nested)
    code = _error_code(parts)
    if code is None:
        return 'http_error'
    if host in _ALI_ENDPOINTS or host.endswith('.maas.aliyuncs.com'):
        if code == 'Arrearage' and status in {
            HTTPStatus.BAD_REQUEST,
            HTTPStatus.FORBIDDEN,
            HTTPStatus.PAYMENT_REQUIRED,
        }:
            return 'account_overdue'
        if code == 'AllocationQuota.FreeTierOnly' and status == HTTPStatus.FORBIDDEN:
            return 'quota_exhausted'
    if status != HTTPStatus.TOO_MANY_REQUESTS:
        return 'http_error'
    if host == 'open.bigmodel.cn' and code == '1113' and any('code' in p for p in parts):
        return 'insufficient_balance'
    if host == 'zhenze-huhehaote.cmecloud.cn':
        messages = [part['message'] for part in parts if 'message' in part]
        if messages and all(isinstance(msg, str) and _MONTHLY_TOKEN_LIMIT.fullmatch(msg.strip()) for msg in messages):
            return 'monthly_quota_exhausted'
    if code == 'insufficient_quota':
        return 'quota_exhausted'
    return 'http_error'


def http_provider_error(host: str, status: int, body: object, error_type: ProviderExceptionType) -> ProviderError:
    reason = _http_reason(host, status, body)
    return ProviderError(
        definitive_rejection=status in {400, 401, 403, 404, 422, 429}
        or reason in {'insufficient_balance', 'account_overdue'},
        reason=reason,
        upstream_status=status,
        upstream_error_type=error_type,
        rate_limit_metric=_rate_limit_metric(body)
        if status == HTTPStatus.TOO_MANY_REQUESTS and reason == 'http_error'
        else 'unknown',
    )


def _rate_limit_metric(body: object) -> ProviderRateLimitMetric:
    if not isinstance(body, dict):
        return 'unknown'
    messages = [body.get('message')]
    nested = body.get('error')
    if isinstance(nested, dict):
        messages.append(nested.get('message'))
    metrics: set[ProviderRateLimitMetric] = set()
    for message in messages:
        if not isinstance(message, str):
            continue
        # Only a documented, unambiguous suffix becomes a fixed category.
        # The original message and any other response fields never leave here.
        if message.count('Details:') > 1:
            return 'unknown'
        match = _RATE_LIMIT_DETAIL.search(message)
        if match is not None:
            metrics.add(cast('ProviderRateLimitMetric', match[1].lower()))
    return next(iter(metrics)) if len(metrics) == 1 else 'unknown'


def provider_error(error: Exception) -> ProviderError:
    cause = error.__cause__ if isinstance(error, APITimeoutError) else error
    if isinstance(cause, (httpx.ConnectTimeout, httpx.PoolTimeout, httpx2.ConnectTimeout, httpx2.PoolTimeout)):
        return ProviderError(
            reason='connect_timeout',
            upstream_error_type='APITimeoutError' if isinstance(error, APITimeoutError) else 'TimeoutException',
        )
    if isinstance(error, APIStatusError):
        return http_provider_error(error.request.url.host, error.status_code, error.body, 'APIStatusError')
    if isinstance(error, httpx.HTTPStatusError):
        body: object = None
        if error.response.status_code in {400, 402, 403, 429}:
            try:
                body = error.response.json()
            except (ValueError, RecursionError, httpx.ResponseNotRead):
                pass
        return http_provider_error(error.request.url.host, error.response.status_code, body, 'HTTPStatusError')
    for exception_class, reason, error_type in _EXCEPTION_CATEGORIES:
        if isinstance(error, exception_class):
            return ProviderError(reason=reason, upstream_error_type=error_type)
    return ProviderError()
