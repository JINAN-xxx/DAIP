from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zhiheng.runtime.orm import Outbox, Run
from zhiheng.shared.time import utcnow


@dataclass(frozen=True)
class OutboxDelivery:
    id: UUID
    run_id: UUID
    hint: object
    resource_type: str = ''


class OutboxStore:
    async def pending(self, session: AsyncSession, *, payload_path: tuple[str, ...]) -> list[OutboxDelivery]:
        if not payload_path:
            raise ValueError('A delivery hint path is required')
        rows = await session.execute(
            select(Outbox.id, Outbox.run_id, Run.payload[payload_path], Run.resource_type)
            .join(Run)
            .where(
                Run.status == 'pending',
                or_(Outbox.sent_at.is_(None), Outbox.sent_at < utcnow() - timedelta(seconds=15)),
            )
            .limit(100)
        )
        return [OutboxDelivery(row[0], row[1], row[2], row[3]) for row in rows]

    async def mark_attempted(self, session: AsyncSession, outbox_ids: list[UUID]) -> None:
        """Apply the retry delay to enqueued, deduplicated or deferred deliveries."""
        # Publishers can see overlapping batches. Acquire their row locks in the same order.
        batch = select(Outbox.id).where(Outbox.id.in_(outbox_ids)).order_by(Outbox.id).with_for_update()
        await session.execute(update(Outbox).where(Outbox.id.in_(batch)).values(sent_at=utcnow()))
