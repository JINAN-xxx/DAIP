"""Billing-owned projections for access policy; no ledger mutations are exposed."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import case, func, select

from daip.modules.billing.contracts import InvocationIdentity, KeyUsageFacts
from daip.modules.billing.orm import Invocation
from daip.runtime.orm import Run

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


# Each assistant tool follow-up and summary uses its parent request's concurrency slot.
ASSISTANT_CHILDREN = ('agent_summary', 'assistant_skill_model', 'assistant_tool_model')


class UsageFactsService:
    async def key_usage(
        self,
        session: AsyncSession,
        key_ids: tuple[UUID, ...],
        *,
        month: str,
        currency: str,
        admitting_run_id: UUID | None = None,
    ) -> KeyUsageFacts:
        # Keep the slot occupied until every child drains, even if the parent stops first.
        slot = case((Run.resource_type.in_(ASSISTANT_CHILDREN), Run.resource_id), else_=Run.id)
        active_query = (
            select(func.count(slot.distinct()))
            .select_from(Invocation)
            .join(Run, Run.id == Invocation.run_id)
            .where(Invocation.key_id.in_(key_ids), Run.status.in_(('pending', 'running', 'cancel_requested')))
        )
        if admitting_run_id is not None:
            parent = (
                select(Run.resource_id)
                .where(Run.id == admitting_run_id, Run.resource_type.in_(ASSISTANT_CHILDREN))
                .correlate(None)
                .scalar_subquery()
            )
            active_query = active_query.where(slot.is_distinct_from(parent))
        active = await session.scalar(active_query)
        # Unknown usage keeps the original money reservation; confirmed costs replace it.
        spent = await session.scalar(
            select(func.coalesce(func.sum(func.coalesce(Invocation.billable_cost, Invocation.reserved_cost)), 0)).where(
                Invocation.key_id.in_(key_ids), Invocation.quota_month == month, Invocation.currency == currency
            )
        )
        return KeyUsageFacts(active=active or 0, spent=spent or Decimal(0))

    async def invocation_identity(self, session: AsyncSession, run_id: UUID) -> InvocationIdentity | None:
        row = await session.scalar(select(Invocation).where(Invocation.run_id == run_id))
        if row is None:
            return None
        return InvocationIdentity(row.application_id, row.key_id, row.user_id, row.model_id)
