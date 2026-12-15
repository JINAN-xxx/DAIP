"""Application-owner diagnostics without credentials or request contents."""

from datetime import datetime
from http import HTTPStatus
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from daip.modules.developer.keys import DeveloperIdentity
from daip.modules.developer.orm import DeveloperKey, PublicRequestLog


async def record_public_request(
    session: AsyncSession,
    identity: DeveloperIdentity,
    request_id: UUID,
    method: str,
    route: str,
    status: int,
    error_code: str | None,
) -> None:
    # Admission locks Key then App. Acquire the log's foreign-key locks
    # in that order as well, before PostgreSQL checks them during insertion.
    await session.execute(
        select(DeveloperKey.id).where(DeveloperKey.id == identity.key_id).with_for_update(read=True, key_share=True)
    )
    session.add(
        PublicRequestLog(
            id=request_id,
            application_id=identity.application_id,
            key_id=identity.key_id,
            method=method,
            route=route,
            status=status,
            error_code=error_code,
        )
    )


class ApplicationRequestSummary(BaseModel):
    last_request_at: datetime | None
    recorded_requests: int
    failed_requests: int
    limit_rejections: int
    points_rejections: int


async def summarize_public_requests(
    session: AsyncSession, application_id: UUID, since: datetime
) -> ApplicationRequestSummary:
    recent = PublicRequestLog.created_at >= since
    statement = select(
        func.max(PublicRequestLog.created_at).label('last_request_at'),
        func.count().filter(recent).label('recorded_requests'),
        func.count().filter(recent, PublicRequestLog.status >= HTTPStatus.BAD_REQUEST).label('failed_requests'),
        func.count()
        .filter(
            recent,
            PublicRequestLog.error_code.in_(('rate_limit_exceeded', 'resource_rate_limit', 'mcp_concurrency_limit')),
        )
        .label('limit_rejections'),
        func.count()
        .filter(recent, PublicRequestLog.error_code == 'key_points_limit_exceeded')
        .label('points_rejections'),
    ).where(PublicRequestLog.application_id == application_id)
    row = (await session.execute(statement)).mappings().one()
    return ApplicationRequestSummary.model_validate(row)


async def list_public_requests(
    session: AsyncSession, application_id: UUID, page: int, page_size: int
) -> dict[str, object]:
    query = select(PublicRequestLog).where(PublicRequestLog.application_id == application_id)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await session.scalars(
        query.order_by(PublicRequestLog.created_at.desc(), PublicRequestLog.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return {
        'items': [
            {
                'id': row.id,
                'method': row.method,
                'route': row.route,
                'status': row.status,
                'error_code': row.error_code,
                'created_at': row.created_at,
            }
            for row in rows
        ],
        'total': total or 0,
        'page': page,
        'page_size': page_size,
    }
