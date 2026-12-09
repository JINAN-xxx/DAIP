"""Migration-only declaration inventory; excluded from business public contracts."""

from sqlalchemy import Table

from daip.infrastructure.database import Base
from daip.modules.chat.actions.schema import (
    schema_tables as action_schema_tables,
)
from daip.modules.chat.context_orm import ContextSnapshot, ContextState, SummaryTask
from daip.modules.chat.orm import ChatMessage, Conversation


def schema_tables() -> tuple[Table, ...]:
    """Explicit declaration inventory used only by migration composition."""
    return (
        Base.metadata.tables[Conversation.__tablename__],
        Base.metadata.tables[ChatMessage.__tablename__],
        Base.metadata.tables[ContextState.__tablename__],
        Base.metadata.tables[SummaryTask.__tablename__],
        Base.metadata.tables[ContextSnapshot.__tablename__],
        *action_schema_tables(),
    )
