"""Migration-only declaration inventory; excluded from business public contracts."""

from sqlalchemy import Table

from zhiheng.infrastructure.database import Base
from zhiheng.modules.agents.orm import (
    Agent,
    AgentRunAudit,
    AssistantConversation,
    AssistantSummary,
    AssistantTurn,
    PlazaApplication,
)


def schema_tables() -> tuple[Table, ...]:
    return tuple(
        Base.metadata.tables[row.__tablename__]
        for row in (Agent, AssistantSummary, AgentRunAudit, AssistantConversation, AssistantTurn, PlazaApplication)
    )
