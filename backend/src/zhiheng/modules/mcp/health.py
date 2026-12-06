"""Short-lived connection results shared by MCP management and tool views."""

from contextlib import suppress
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from zhiheng.modules.mcp.orm import McpServer

CONNECTION_TTL_SECONDS = 150
CONNECTION_REFRESH_SECONDS = 60


class McpConnectionStatus:
    def __init__(self, redis: Redis, namespace: str) -> None:
        self.redis = redis
        self.namespace = namespace

    def _key(self, server_id: UUID, version: int) -> str:
        return f'{self.namespace}:mcp:connection:{server_id}:{version}'

    async def claim_refresh(self) -> bool:
        try:
            return bool(
                await self.redis.set(
                    f'{self.namespace}:mcp:connection:refresh', '1', nx=True, ex=CONNECTION_REFRESH_SECONDS
                )
            )
        except RedisError:
            return False

    async def record(self, server_id: UUID, version: int, connected: bool) -> None:
        with suppress(RedisError):
            await self.redis.set(self._key(server_id, version), str(int(connected)), ex=CONNECTION_TTL_SECONDS)

    async def read(self, servers: list[McpServer]) -> dict[UUID, bool]:
        keys = {server.id: self._key(server.id, server.version) for server in servers if server.enabled}
        if not keys:
            return {}
        try:
            values = await self.redis.mget(list(keys.values()))
        except RedisError:
            return {}
        return {identifier: value == '1' for identifier, value in zip(keys, values, strict=True) if value in {'0', '1'}}
