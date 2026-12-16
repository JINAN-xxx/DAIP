"""Migration-only declaration inventory; excluded from business public contracts."""

from sqlalchemy import Table

from daip.infrastructure.database import Base
from daip.modules.work.orm import (
    WorkArtifact,
    WorkInput,
    WorkMember,
    WorkMessage,
    WorkSandboxLease,
    WorkSchedule,
    WorkScheduleRun,
    WorkStep,
    WorkTask,
)


def schema_tables() -> tuple[Table, ...]:
    return tuple(
        Base.metadata.tables[row.__tablename__]
        for row in (
            WorkTask,
            WorkMember,
            WorkMessage,
            WorkInput,
            WorkStep,
            WorkArtifact,
            WorkSandboxLease,
            WorkSchedule,
            WorkScheduleRun,
        )
    )
