"""Durable, transaction-scoped admission; the caller holds the key row lock."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import func, or_, select, text

from zhiheng.modules.billing.public import reserved_cost
from zhiheng.modules.developer.orm import DeveloperKey, KeyMinuteBucket
from zhiheng.shared.errors import AppError
from zhiheng.shared.time import utcnow

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from zhiheng.modules.billing.public import UsageFactsPort
    from zhiheng.modules.models.public import RateInfo


async def quota_members(session: AsyncSession, key: DeveloperKey) -> tuple[UUID, ...]:
    root = key.grant_family_id or key.id
    return tuple(
        await session.scalars(
            select(DeveloperKey.id).where(
                DeveloperKey.application_id == key.application_id,
                or_(DeveloperKey.id == root, DeveloperKey.grant_family_id == root),
            )
        )
    )


async def lock_quota(session: AsyncSession, key: DeveloperKey) -> None:
    await session.execute(
        text('SELECT pg_advisory_xact_lock(hashtextextended(:family, 0))'),
        {'family': f'developer-quota:{key.grant_family_id or key.id}'},
    )


async def minute_bucket(session: AsyncSession, key_id: UUID, minute: int) -> KeyMinuteBucket:
    bucket = await session.scalar(
        select(KeyMinuteBucket).where(KeyMinuteBucket.key_id == key_id, KeyMinuteBucket.minute == minute)
    )
    if bucket is None:
        bucket = KeyMinuteBucket(key_id=key_id, minute=minute, requests=0, tokens=0)
        session.add(bucket)
    return bucket


def inference_rate_limited(now: int) -> AppError:
    return AppError('rate_limit_exceeded', 'API key quota exceeded', 429, details={'retry_after': 60 - now % 60})


async def reserve_request(session: AsyncSession, key: DeveloperKey) -> None:
    await lock_quota(session, key)
    timestamp = utcnow()
    now = int(timestamp.timestamp())
    minute = now // 60
    members = await quota_members(session, key)
    requests = await session.scalar(
        select(func.coalesce(func.sum(KeyMinuteBucket.requests), 0)).where(
            KeyMinuteBucket.key_id.in_(members), KeyMinuteBucket.minute == minute
        )
    )
    if key.rpm_limit is not None and (requests or 0) >= key.rpm_limit:
        raise inference_rate_limited(now)
    bucket = await minute_bucket(session, key.id, minute)
    bucket.requests += 1
    key.last_used_at = timestamp


async def reserve_limits(
    session: AsyncSession,
    key: DeveloperKey,
    tokens: int,
    rate: RateInfo | None,
    *,
    facts: UsageFactsPort,
    run_id: UUID,
    count_request: bool = True,
    enforce_usage_limits: bool = True,
) -> tuple[int, str, Decimal | None]:
    await lock_quota(session, key)
    minute, month, cost = await check_limits(
        session,
        key,
        tokens,
        rate,
        facts=facts,
        admitting_run_id=run_id,
        count_request=count_request,
        enforce_usage_limits=enforce_usage_limits,
    )
    bucket = await minute_bucket(session, key.id, minute)
    bucket.requests += int(count_request)
    bucket.tokens += tokens
    key.last_used_at = utcnow()
    return minute, month, cost


async def check_limits(
    session: AsyncSession,
    key: DeveloperKey,
    tokens: int,
    rate: RateInfo | None,
    *,
    facts: UsageFactsPort,
    admitting_run_id: UUID | None = None,
    count_request: bool = True,
    enforce_usage_limits: bool = True,
) -> tuple[int, str, Decimal | None]:
    """The same native quota rules without consuming an invocation or creating a bucket."""
    now = utcnow()
    minute, month = int(now.timestamp()) // 60, now.strftime('%Y-%m')
    cost = reserved_cost(rate, tokens) if enforce_usage_limits and rate is not None else None
    if enforce_usage_limits and rate is None and key.monthly_budget is not None:
        raise AppError('money_rate_required', '此密钥设有金额预算，模型必须配置同币种金额费率', 409)
    if enforce_usage_limits and key.monthly_budget is not None and rate is not None and rate.currency != key.currency:
        raise AppError('currency_mismatch', 'Rate and budget currencies differ', 409)
    members = await quota_members(session, key)
    requests, used_tokens = (
        await session.execute(
            select(
                func.coalesce(func.sum(KeyMinuteBucket.requests), 0), func.coalesce(func.sum(KeyMinuteBucket.tokens), 0)
            ).where(KeyMinuteBucket.key_id.in_(members), KeyMinuteBucket.minute == minute)
        )
    ).one()
    usage = await facts.key_usage(
        session, members, month=month, currency=key.currency, admitting_run_id=admitting_run_id
    )
    if (count_request and key.rpm_limit is not None and requests >= key.rpm_limit) or (
        key.tpm_limit is not None and used_tokens + tokens > key.tpm_limit
    ):
        raise inference_rate_limited(int(now.timestamp()))
    if key.concurrency_limit is not None and usage.active >= key.concurrency_limit:
        raise AppError('rate_limit_exceeded', 'API key quota exceeded', 429, details={'retry_after': 1})
    if (
        enforce_usage_limits
        and key.monthly_budget is not None
        and (key.monthly_budget == 0 or usage.spent + (cost or Decimal(0)) > key.monthly_budget)
    ):
        raise AppError('rate_limit_exceeded', 'API key quota exceeded', 429)
    return minute, month, cost


async def settle_minute(
    session: AsyncSession,
    *,
    key_id: UUID,
    quota_minute: int | None,
    reserved_tokens: int,
    tokens: int,
) -> None:
    bucket = await session.scalar(
        select(KeyMinuteBucket).where(KeyMinuteBucket.key_id == key_id, KeyMinuteBucket.minute == quota_minute)
    )
    if bucket is None:
        raise RuntimeError('Quota reservation bucket missing')
    bucket.tokens += tokens - reserved_tokens
