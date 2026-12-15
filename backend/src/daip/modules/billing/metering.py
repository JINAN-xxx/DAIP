"""Platform Token and monetary metering, independent of Developer Key policy storage."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, cast

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert

from daip.modules.billing.contracts import (
    ApplicationGovernanceUsage,
    ApplicationUsage,
    DailyTokenUsage,
    DepartmentUsageMember,
    DepartmentUsageRecord,
    DepartmentUsageSummary,
    MeterReservation,
    UsageOutcome,
    UsageRecord,
    UsageSummary,
)
from daip.modules.billing.orm import CreditHold, CreditLedger, Invocation, UsageAccount
from daip.modules.billing.pricing import reserved_cost
from daip.modules.billing.workbench import REPORT_ZONE
from daip.runtime.orm import Run
from daip.shared.errors import AppError
from daip.shared.time import utcnow

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

    from daip.modules.billing.ports import KeyMeteringPolicyPort
    from daip.modules.models.public import RateInfo


DEPARTMENT_CHART_MEMBERS = 5


class MeteringService:
    """Own Token accounts, immutable monetary rate snapshots, and invocation facts."""

    def __init__(
        self,
        keys: KeyMeteringPolicyPort,
        department_of: Callable[[AsyncSession, UUID], Awaitable[UUID | None]] | None = None,
    ) -> None:
        self._keys = keys
        self._department_of = department_of

    async def preflight(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        key_id: UUID,
        tokens: int,
        rate: RateInfo | None,
        points_enforced: bool,
    ) -> MeterReservation:
        key = await self._keys.preflight(
            session,
            key_id,
            tokens,
            rate if points_enforced else None,
            enforce_usage_limits=points_enforced,
        )
        return MeterReservation(points_enforced, key.key_id, key.key_limit, key.quota_members)

    async def require_reservation(
        self,
        session: AsyncSession,
        run_id: UUID,
        user_id: UUID,
        model_id: UUID,
    ) -> MeterReservation:
        invocation = await session.scalar(
            select(Invocation).where(
                Invocation.run_id == run_id,
                Invocation.user_id == user_id,
                Invocation.model_id == model_id,
                Invocation.status == 'pending',
            )
        )
        if invocation is None:
            raise AppError('invocation_unavailable', '模型调用预留不存在或已处理', 409)
        key_limit = None
        if invocation.key_id is not None:
            key_limit = await self._keys.require_reservation(
                session,
                invocation.key_id,
                invocation.application_id,
                invocation.model_id,
                invocation.source,
            )
        return MeterReservation(bool(invocation.points_enforced), invocation.key_id, key_limit)

    async def reserve(  # noqa: PLR0913 - usage and request quota are independently admitted
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        run_id: UUID,
        model_id: UUID,
        source: str,
        tokens: int,
        key_id: UUID | None = None,
        rate: RateInfo | None = None,
        operation: str = 'chat',
        points_enforced: bool = False,
        count_request: bool = True,
    ) -> MeterReservation:
        reserved_tokens = tokens if points_enforced else 0
        rate = rate if points_enforced else None
        key = (
            await self._keys.reserve(
                session,
                key_id,
                tokens,
                rate,
                run_id=run_id,
                count_request=count_request,
                enforce_usage_limits=points_enforced,
            )
            if key_id is not None
            else None
        )
        cost = key.reserved_cost if key else reserved_cost(rate, reserved_tokens) if rate is not None else None

        # Create usage counters once; the row lock serializes reservation and settlement.
        await session.execute(
            insert(UsageAccount)
            .values(user_id=user_id, used_tokens=0, reserved_tokens=0)
            .on_conflict_do_nothing(index_elements=['user_id'])
        )
        account = await session.scalar(
            select(UsageAccount)
            .where(UsageAccount.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if account is None:
            raise RuntimeError('Usage account reservation invariant failed')
        account.reserved_tokens += reserved_tokens
        session.add(
            Invocation(
                run_id=run_id,
                user_id=user_id,
                department_id=await self._department_of(session, user_id) if self._department_of else None,
                model_id=model_id,
                source=source,
                reserved_tokens=reserved_tokens,
                quota_reserved_tokens=tokens if key else None,
                application_id=key.application_id if key else None,
                key_id=key.key_id if key else None,
                operation=operation,
                points_enforced=points_enforced,
                rate_card_id=rate.id if rate else None,
                rate_version=rate.version if rate else None,
                rate_snapshot=rate.model_dump(
                    mode='json', include={'billing_mode', 'input_price', 'output_price', 'cache_price', 'search_price'}
                )
                if rate
                else None,
                currency=rate.currency if rate else None,
                reserved_cost=cost,
                quota_minute=key.quota_minute if key else None,
                quota_month=key.quota_month if key else None,
            )
        )
        await session.flush()
        return MeterReservation(
            points_enforced,
            key.key_id if key else None,
            key.key_limit if key else None,
            key.quota_members if key else (),
        )

    async def settle(
        self,
        session: AsyncSession,
        run_id: UUID,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        rejected_before_execution: bool = False,
        search_units: int | None = None,
        cache_tokens: int | None = None,
        reasoning_tokens: int | None = None,
    ) -> UsageOutcome:
        return await self._settle(
            session,
            run_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            rejected_before_execution=rejected_before_execution,
            search_units=search_units,
            cache_tokens=cache_tokens,
            reasoning_tokens=reasoning_tokens,
        )

    async def reconcile(
        self,
        session: AsyncSession,
        run_id: UUID,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        rejected_before_execution: bool = False,
        search_units: int | None = None,
        cache_tokens: int | None = None,
    ) -> UsageOutcome:
        return await self._settle(
            session,
            run_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            rejected_before_execution=rejected_before_execution,
            search_units=search_units,
            cache_tokens=cache_tokens,
            allow_unknown=True,
        )

    async def _settle(  # noqa: PLR0912 - reconcile partial billing units without inventing diagnostic counters
        self,
        session: AsyncSession,
        run_id: UUID,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        rejected_before_execution: bool = False,
        search_units: int | None = None,
        cache_tokens: int | None = None,
        reasoning_tokens: int | None = None,
        allow_unknown: bool = False,
    ) -> UsageOutcome:
        invocation = await session.scalar(
            select(Invocation)
            .where(Invocation.run_id == run_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if invocation is None:
            if allow_unknown:
                raise AppError('invocation_unavailable', '模型调用预留不存在或已处理', 409)
            raise RuntimeError('Invocation reservation is missing')
        if allow_unknown:
            self._validate_reconciliation(
                invocation,
                {
                    'input_tokens': input_tokens,
                    'output_tokens': output_tokens,
                    'search_units': search_units,
                    'cache_tokens': cache_tokens,
                    'reasoning_tokens': reasoning_tokens,
                },
                rejected_before_execution=rejected_before_execution,
            )
        if invocation.status != ('unknown' if allow_unknown else 'pending'):
            return self._outcome(invocation)
        if invocation.key_id is not None:
            await self._keys.lock(session, invocation.key_id)
        if rejected_before_execution:
            input_tokens, output_tokens, search_units = 0, 0, 0
            cache_tokens, reasoning_tokens = 0, 0
        elif allow_unknown:
            input_tokens = invocation.input_tokens if input_tokens is None else input_tokens
            output_tokens = invocation.output_tokens if output_tokens is None else output_tokens
            search_units = invocation.search_units if search_units is None else search_units
            cache_tokens = invocation.cache_tokens if cache_tokens is None else cache_tokens
            reasoning_tokens = invocation.reasoning_tokens if reasoning_tokens is None else reasoning_tokens
        if any(
            value is not None and value < 0
            for value in (
                input_tokens,
                output_tokens,
                cache_tokens,
                reasoning_tokens,
                search_units,
            )
        ) or (input_tokens is not None and (cache_tokens or 0) > input_tokens):
            raise ValueError('Invalid model usage')
        snapshot = invocation.rate_snapshot
        invocation.search_units = search_units
        invocation.cache_tokens = cache_tokens
        invocation.reasoning_tokens = reasoning_tokens
        # A provider can confirm a search charge without reporting any Tokens.
        # Preserve the missing Token counters and still enforce the real money
        # amount on the next admission against the key's currency budget.
        if snapshot is not None and snapshot['billing_mode'] == 'search_unit' and search_units is not None:
            invocation.billable_cost = Decimal(snapshot['search_price']) * search_units
        missing = (
            input_tokens is None
            or output_tokens is None
            or (
                invocation.operation == 'rerank'
                and (invocation.points_enforced or snapshot is not None)
                and search_units is None
            )
        )
        # Unknown outcomes may subsequently waive their credit hold. Take the
        # Token lock before the credit account even when counters are missing.
        account = await session.scalar(
            select(UsageAccount)
            .where(UsageAccount.user_id == invocation.user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if account is None:
            raise RuntimeError('Usage account is missing')
        if missing:
            invocation.input_tokens, invocation.output_tokens = input_tokens, output_tokens
            invocation.status = 'unknown'
            search_confirmed = (
                invocation.points_enforced and invocation.operation == 'rerank' and search_units is not None
            )
            if allow_unknown and not search_confirmed:
                raise AppError('usage_required', '核对需要完整的实际用量或确认未执行', 422)
            return await self._flush_outcome(session, invocation)
        assert input_tokens is not None and output_tokens is not None
        if snapshot is not None:
            invocation.billable_cost = (
                Decimal(snapshot['search_price']) * (search_units or 0)
                if snapshot['billing_mode'] == 'search_unit'
                else Decimal(snapshot['input_price']) * (input_tokens - (cache_tokens or 0))
                + Decimal(snapshot['cache_price']) * (cache_tokens or 0)
                + Decimal(snapshot['output_price']) * output_tokens
            )
        if invocation.key_id is not None:
            await self._keys.settle_minute(
                session,
                key_id=invocation.key_id,
                quota_minute=invocation.quota_minute,
                reserved_tokens=invocation.reserved_tokens
                if invocation.quota_reserved_tokens is None
                else invocation.quota_reserved_tokens,
                tokens=input_tokens + output_tokens,
            )
        # The waiver already released this estimate; late real usage can still
        # be recorded without subtracting that reservation a second time.
        if not (allow_unknown and await self._failure_waived(session, run_id)):
            account.reserved_tokens -= invocation.reserved_tokens
        invocation.charged_tokens = input_tokens + output_tokens
        account.used_tokens += invocation.charged_tokens
        invocation.input_tokens, invocation.output_tokens = input_tokens, output_tokens
        invocation.status = 'known'
        return await self._flush_outcome(session, invocation)

    async def _flush_outcome(self, session: AsyncSession, invocation: Invocation) -> UsageOutcome:
        invocation.version += 1
        await session.flush()
        return self._outcome(invocation)

    @staticmethod
    async def _failure_waived(session: AsyncSession, run_id: UUID) -> bool:
        return (
            await session.scalar(
                select(CreditLedger.id)
                .where(CreditLedger.run_id == run_id, CreditLedger.kind == 'failure_waive')
                .limit(1)
            )
            is not None
        )

    @staticmethod
    def _validate_reconciliation(
        invocation: Invocation,
        values: dict[str, int | None],
        *,
        rejected_before_execution: bool,
    ) -> None:
        if invocation.status == 'pending':
            raise AppError('reconciliation_unavailable', '只有未知用量可以进行核对', 409)
        known = {name: getattr(invocation, name) for name in values}
        if rejected_before_execution and any(value not in (None, 0) for value in (*known.values(), *values.values())):
            raise AppError('usage_conflict', '已报告消耗的调用不能确认为未执行', 409)
        if any(
            value is not None and known[name] is not None and value != known[name] for name, value in values.items()
        ):
            raise AppError('usage_conflict', '已知用量不可覆盖，核对仅能补充未知用量', 409)

    @staticmethod
    def record(row: Invocation) -> UsageRecord:
        return UsageRecord.model_validate({name: getattr(row, name) for name in UsageRecord.model_fields})

    async def summary(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        page: int = 1,
        page_size: int = 100,
        source: str | None = None,
        status: str | None = None,
        include_trend: bool = False,
    ) -> UsageSummary:
        account = await session.get(UsageAccount, user_id)
        conditions = [Invocation.user_id == user_id]
        if source:
            conditions.append(Invocation.source == source)
        if status:
            conditions.append(Invocation.status == status)
        total = await session.scalar(select(func.count()).select_from(Invocation).where(*conditions)) or 0
        rows = await session.scalars(
            select(Invocation)
            .where(*conditions)
            .order_by(Invocation.created_at.desc(), Invocation.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return UsageSummary(
            used_tokens=account.used_tokens if account else 0,
            reserved_tokens=account.reserved_tokens if account else 0,
            total=total,
            page=page,
            page_size=page_size,
            records=[self.record(row) for row in rows],
            trend=await self._usage_trend(session, conditions) if include_trend else [],
        )

    @staticmethod
    async def _usage_trend(session: AsyncSession, conditions: list[ColumnElement[bool]]) -> list[DailyTokenUsage]:
        now = utcnow()
        first_day = now.astimezone(REPORT_ZONE).date() - timedelta(days=13)
        since = datetime.combine(first_day, datetime.min.time(), REPORT_ZONE)
        day = func.date(func.timezone(REPORT_ZONE.key, Invocation.created_at))
        rows = await session.execute(
            select(day, func.sum(Invocation.input_tokens), func.sum(Invocation.output_tokens))
            .where(*conditions, Invocation.created_at >= since, Invocation.created_at <= now)
            .group_by(day)
        )
        points = {
            day_value: DailyTokenUsage(day=day_value, input_tokens=input_tokens or 0, output_tokens=output_tokens or 0)
            for day_value, input_tokens, output_tokens in rows
        }
        days = [first_day + timedelta(days=offset) for offset in range(14)]
        return [points.get(day_value, DailyTokenUsage(day=day_value)) for day_value in days]

    async def department_usage(
        self,
        session: AsyncSession,
        departments: tuple[UUID, ...],
        *,
        page: int,
        page_size: int,
        since: datetime | None,
        until: datetime | None,
        model_id: UUID | None,
        matching_model_ids: set[UUID] | None = None,
        member_page: int = 1,
    ) -> DepartmentUsageSummary:
        conditions: list[ColumnElement[bool]] = [Invocation.department_id.in_(departments)]
        if since is not None:
            conditions.append(Invocation.created_at >= since)
        if until is not None:
            conditions.append(Invocation.created_at < until)
        if model_id is not None:
            conditions.append(Invocation.model_id == model_id)
        if matching_model_ids is not None:
            conditions.append(Invocation.model_id.in_(matching_model_ids))
        per_member = (
            select(
                Invocation.user_id,
                func.count().label('calls'),
                func.coalesce(func.sum(Invocation.input_tokens), 0).label('input_tokens'),
                func.coalesce(func.sum(Invocation.output_tokens), 0).label('output_tokens'),
                func.count().filter(Invocation.status == 'unknown').label('unknown'),
                func.coalesce(func.sum(CreditHold.charged_points), 0).label('points'),
            )
            .outerjoin(CreditHold, CreditHold.run_id == Invocation.run_id)
            .where(*conditions)
            .group_by(Invocation.user_id)
            .cte('department_member_usage')
        )
        totals = select(
            func.count().label('members_total'),
            func.coalesce(func.sum(per_member.c.calls), 0).label('total'),
            func.coalesce(func.sum(per_member.c.input_tokens), 0).label('total_input'),
            func.coalesce(func.sum(per_member.c.output_tokens), 0).label('total_output'),
            func.coalesce(func.sum(per_member.c.unknown), 0).label('unknown'),
            func.coalesce(func.sum(per_member.c.points), 0).label('points'),
        ).subquery()
        member_columns = per_member.c
        token_total = member_columns.input_tokens + member_columns.output_tokens
        ranking = select(
            member_columns.user_id,
            member_columns.calls,
            member_columns.input_tokens,
            member_columns.output_tokens,
            func.row_number().over(order_by=(token_total.desc(), member_columns.user_id)).label('position'),
        ).subquery()
        first_position = (member_page - 1) * page_size + 1
        last_position = first_position + page_size - 1
        aggregates = (
            (
                await session.execute(
                    select(totals, ranking)
                    .select_from(
                        totals.outerjoin(
                            ranking,
                            or_(
                                ranking.c.position <= DEPARTMENT_CHART_MEMBERS,
                                ranking.c.position.between(first_position, last_position),
                            ),
                        )
                    )
                    .order_by(ranking.c.position)
                )
            )
            .mappings()
            .all()
        )
        totals_row = aggregates[0]
        members = [
            (row['position'], DepartmentUsageMember.model_validate(row))
            for row in aggregates
            if row['position'] is not None
        ]
        rows = await session.execute(
            select(Invocation, CreditHold.charged_points)
            .outerjoin(CreditHold, CreditHold.run_id == Invocation.run_id)
            .where(*conditions)
            .order_by(Invocation.created_at.desc(), Invocation.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return DepartmentUsageSummary(
            total=totals_row['total'],
            input_tokens=totals_row['total_input'],
            output_tokens=totals_row['total_output'],
            unknown=totals_row['unknown'],
            points=totals_row['points'],
            records=[self._department_usage_record(invocation, charged) for invocation, charged in rows],
            members_total=totals_row['members_total'],
            members=[member for position, member in members if first_position <= position <= last_position],
            chart_members=[
                member
                for position, member in members
                if position <= DEPARTMENT_CHART_MEMBERS and member.input_tokens + member.output_tokens > 0
            ],
        )

    @staticmethod
    def _department_usage_record(row: Invocation, points: Decimal | None) -> DepartmentUsageRecord:
        assert row.department_id is not None
        return DepartmentUsageRecord(
            **MeteringService.record(row).model_dump(),
            department_id=row.department_id,
            user_id=row.user_id,
            points=points,
        )

    async def department_record(
        self, session: AsyncSession, departments: tuple[UUID, ...], run_id: UUID
    ) -> DepartmentUsageRecord:
        result = (
            await session.execute(
                select(Invocation, CreditHold.charged_points)
                .outerjoin(CreditHold, CreditHold.run_id == Invocation.run_id)
                .where(Invocation.run_id == run_id, Invocation.department_id.in_(departments))
            )
        ).one_or_none()
        if result is None:
            raise AppError('usage_not_found', '调用记录不存在', 404)
        return self._department_usage_record(result[0], result[1])

    async def application_governance_usage(
        self, session: AsyncSession, application_id: UUID, since: datetime
    ) -> ApplicationGovernanceUsage:
        recent = Invocation.created_at >= since
        statement = (
            select(
                func.max(Invocation.created_at).label('last_invoked_at'),
                func.count().filter(recent).label('executions'),
                func.count().filter(recent, Run.status == 'completed').label('completed'),
                func.count().filter(recent, Run.status.in_(('failed', 'interrupted'))).label('failed'),
                func.count().filter(recent, Invocation.status == 'unknown').label('unconfirmed_usage'),
                func.coalesce(func.sum(Invocation.input_tokens).filter(recent), 0).label('input_tokens'),
                func.coalesce(func.sum(Invocation.output_tokens).filter(recent), 0).label('output_tokens'),
                func.coalesce(func.sum(CreditHold.charged_points).filter(recent), 0).label('charged_points'),
            )
            .outerjoin(Run, Run.id == Invocation.run_id)
            .outerjoin(CreditHold, CreditHold.run_id == Invocation.run_id)
            .where(Invocation.application_id == application_id)
        )
        row = (await session.execute(statement)).mappings().one()
        return ApplicationGovernanceUsage.model_validate(row)

    async def application_usage(
        self,
        session: AsyncSession,
        application_id: UUID,
        page: int,
        page_size: int,
        operation: str | None,
        status: str | None,
    ) -> dict[str, object]:
        query = (
            select(Invocation, Run)
            .join(Run, Run.id == Invocation.run_id)
            .where(Invocation.application_id == application_id)
        )
        if operation:
            query = query.where(Invocation.operation == operation)
        if status:
            query = query.where(Invocation.status == status)
        total = await session.scalar(select(func.count()).select_from(query.subquery()))
        rows = await session.execute(
            query.order_by(Invocation.created_at.desc(), Invocation.id).offset((page - 1) * page_size).limit(page_size)
        )
        items = []
        for invocation, run in rows:
            info = ApplicationUsage.model_validate(invocation, from_attributes=True)
            items.append(
                {
                    **info.model_dump(mode='json'),
                    'run_status': run.status,
                    'error': {'code': run.error_code, 'message': run.error_message} if run.error_code else None,
                }
            )
        return {'items': items, 'total': total or 0, 'page': page, 'page_size': page_size}

    @staticmethod
    def _outcome(invocation: Invocation) -> UsageOutcome:
        return UsageOutcome(
            input_tokens=invocation.input_tokens,
            output_tokens=invocation.output_tokens,
            status=cast("Literal['pending', 'known', 'unknown']", invocation.status),
            points_enforced=bool(invocation.points_enforced),
        )
