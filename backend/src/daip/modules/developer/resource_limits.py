"""Resource traffic never consumes model RPM/TPM, reservations, or balances."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import cast
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from daip.modules.developer.keys import DeveloperIdentity, KeyService
from daip.modules.developer.limits import lock_quota, quota_members
from daip.modules.developer.orm import DeveloperKey, ResourceMinuteBucket
from daip.modules.developer.scopes import RESOURCE_RPM_MAX
from daip.shared.errors import AppError
from daip.shared.time import utcnow

logger = logging.getLogger(__name__)
MCP_LEASE_SECONDS = 60
MCP_CALL_SECONDS = 45

# Redis time gives all API processes the same window and the script atomically
# removes expired leases and admits one new call.
ACQUIRE_MCP_SLOT = """
local now = tonumber(redis.call('TIME')[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
    return 0
end
redis.call('ZADD', KEYS[1], now + tonumber(ARGV[3]), ARGV[2])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
return 1
"""


class ResourceLimitService:
    def __init__(self, keys: KeyService, redis: Redis, namespace: str, *, platform_rpm: int = RESOURCE_RPM_MAX) -> None:
        if type(platform_rpm) is not int or not 1 <= platform_rpm <= RESOURCE_RPM_MAX:
            raise ValueError('Invalid platform resource RPM')
        self.keys, self.platform_rpm = keys, platform_rpm
        self.redis, self.namespace = redis, namespace

    def effective_rpm(self, key_limit: int) -> int:
        return min(key_limit, self.platform_rpm)

    @asynccontextmanager
    async def mcp_slot(
        self, sessions: async_sessionmaker[AsyncSession], identity: DeveloperIdentity
    ) -> AsyncIterator[None]:
        async with sessions() as session:
            await self.keys.authorize_identity(session, identity, (), scope='mcp:invoke')
            key = await session.get_one(DeveloperKey, identity.key_id)
            limit = key.concurrency_limit
            family = key.grant_family_id or key.id
        if limit is None:
            yield
            return
        slot = f'{self.namespace}:mcp-concurrency:{family}'
        lease = uuid4().hex
        try:
            acquired = await cast(
                'Awaitable[int]', self.redis.eval(ACQUIRE_MCP_SLOT, 1, slot, str(limit), lease, str(MCP_LEASE_SECONDS))
            )
        except RedisError as error:
            logger.warning('MCP concurrency admission unavailable (%s)', type(error).__name__)
            raise AppError('resource_limits_unavailable', '暂时无法检查 MCP 并发额度', 503) from None
        if not acquired:
            raise AppError('mcp_concurrency_limit', 'MCP 工具并发数已达上限', 429, details={'retry_after': 1})
        try:
            async with asyncio.timeout(MCP_CALL_SECONDS):
                yield
        except TimeoutError:
            raise AppError('mcp_timeout', 'MCP 服务响应超时', 504) from None
        finally:
            try:
                await self.redis.zrem(slot, lease)
            except RedisError as error:
                logger.warning('MCP concurrency lease will expire (%s)', type(error).__name__)

    async def consume(self, session: AsyncSession, identity: DeveloperIdentity) -> None:
        await self.keys.revalidate(session, identity, lock=True)
        key = await session.get_one(DeveloperKey, identity.key_id)
        await lock_quota(session, key)
        timestamp = utcnow()
        now = int(timestamp.timestamp())
        minute = now // 60
        members = await quota_members(session, key)
        count = await session.scalar(
            select(func.coalesce(func.sum(ResourceMinuteBucket.requests), 0)).where(
                ResourceMinuteBucket.key_id.in_(members), ResourceMinuteBucket.minute == minute
            )
        )
        if (count or 0) >= self.effective_rpm(key.resource_rpm_limit):
            raise AppError('resource_rate_limit', '资源请求频率超过上限', 429, details={'retry_after': 60 - now % 60})
        bucket = await session.get(ResourceMinuteBucket, (identity.key_id, minute), populate_existing=True)
        if bucket is None:
            bucket = ResourceMinuteBucket(key_id=identity.key_id, minute=minute, requests=0)
            session.add(bucket)
        bucket.requests += 1
        key.last_used_at = timestamp
        await session.flush()
