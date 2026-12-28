"""Migration-only declaration inventory; excluded from business public contracts."""

from sqlalchemy import Table

from daip.infrastructure.database import Base
from daip.modules.identity.admin_orm import (
    IdentityDepartment,
    IdentityRole,
    IdentityUserRole,
)
from daip.modules.identity.orm import IdentitySession, IdentityUser
from daip.modules.identity.sso_orm import SsoEmployee, SsoPolicy, SsoSyncRun


def schema_tables() -> tuple[Table, ...]:
    """Explicit declaration inventory used only by migration composition."""
    return tuple(
        Base.metadata.tables[model.__tablename__]
        for model in (
            IdentityDepartment,
            IdentityRole,
            IdentityUser,
            IdentityUserRole,
            IdentitySession,
            SsoEmployee,
            SsoPolicy,
            SsoSyncRun,
        )
    )
