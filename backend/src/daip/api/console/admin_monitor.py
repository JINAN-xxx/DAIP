"""Administrator HTTP endpoint for runtime status."""

from fastapi import APIRouter

from daip.api.common.dependencies import ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.platform_access import console_access
from daip.application.admin.monitor import MonitorInfo, read_monitor

router = APIRouter(prefix='/api/admin', tags=['admin-monitor'])


@router.get('/monitor')
@console_access()
async def monitor(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> MonitorInfo:
    return await read_monitor(
        session,
        principal,
        container.redis,
        worker_heartbeats_key=container.settings.worker_heartbeats_key,
        worker_health_key=container.settings.worker_health_key,
    )
