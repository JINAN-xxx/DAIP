"""Map inference DTOs into the existing durable admission use case."""

from uuid import UUID

from fastapi import Request

from daip.api.common.auth import bearer
from daip.api.inference.schemas import PublicBody
from daip.bootstrap.container import Container
from daip.modules.models.public import AgentModelMessage, ModelMessage
from daip.runtime.contracts import RunSnapshot


async def admit(
    container: Container,
    request: Request,
    operation: str,
    messages: tuple[ModelMessage, ...],
    body: PublicBody,
    options: dict[str, object],
    *,
    agent_messages: tuple[AgentModelMessage, ...] = (),
    tools: tuple[dict[str, object], ...] = (),
) -> tuple[RunSnapshot, UUID, str]:
    token = bearer(request)
    await container.database.require_schema()
    async with container.database.sessions.begin() as session:
        run, identity = await container.public_runs.admit(
            session,
            token,
            model_id=body.model,
            operation=operation,
            messages=messages,
            options=options,
            agent_messages=agent_messages,
            tools=tools,
        )
    return run, identity.owner_id, token
