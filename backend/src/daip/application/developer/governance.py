"""Read-only platform diagnostics for a development application."""

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from http import HTTPStatus
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_serializer
from sqlalchemy.ext.asyncio import AsyncSession

from daip.application.access import ResourceAccessService
from daip.modules.agents.public import AgentService
from daip.modules.billing.public import ApplicationGovernanceUsage, MeteringService
from daip.modules.developer.public import (
    ApplicationGovernanceInfo,
    ApplicationRequestSummary,
    ApplicationService,
    KeyInfo,
    ResourceLimitService,
    summarize_public_requests,
)
from daip.modules.mcp.public import McpService
from daip.modules.models.public import ModelService
from daip.shared.errors import AppError
from daip.shared.platform_permissions import has_capability
from daip.shared.principal import Principal
from daip.shared.time import utcnow


class AuthorizationItem(BaseModel):
    id: UUID
    name: str | None
    status: Literal['available', 'unavailable', 'not_granted']
    model: str | None = None
    actions: list[str] = Field(default_factory=list)


class AuthorizationTotal(BaseModel):
    configured: int
    unavailable: int
    items: list[AuthorizationItem]


class ApplicationAuthorizations(BaseModel):
    models: AuthorizationTotal
    assistants: AuthorizationTotal
    knowledge_bases: AuthorizationTotal
    mcp_tools: AuthorizationTotal


class LimitRange(BaseModel):
    minimum: Decimal
    maximum: Decimal
    configured_keys: int

    @field_serializer('minimum', 'maximum', when_used='json')
    def decimal_string(self, value: Decimal) -> str:
        return format(value, 'f')

    @classmethod
    def of(cls, values: Sequence[int | Decimal | None]) -> 'LimitRange | None':
        limits = [value for value in values if value is not None]
        if not limits:
            return None
        return cls(minimum=Decimal(min(limits)), maximum=Decimal(max(limits)), configured_keys=len(limits))


class ApplicationLimits(BaseModel):
    resource_rpm: LimitRange | None
    rpm: LimitRange | None
    tpm: LimitRange | None
    concurrency: LimitRange | None
    monthly_points: LimitRange | None
    monthly_budgets: dict[str, LimitRange | None]


class ApplicationGovernanceDetail(BaseModel):
    application: ApplicationGovernanceInfo
    window_start: datetime
    last_called_at: datetime | None
    owner_account_active: bool
    owner_can_invoke: bool
    usable_keys: int
    expired_keys: int
    revoked_keys: int
    limits: ApplicationLimits
    requests: ApplicationRequestSummary
    usage: ApplicationGovernanceUsage
    authorizations: ApplicationAuthorizations


class ApplicationGovernanceService:
    def __init__(
        self,
        applications: ApplicationService,
        access: ResourceAccessService,
        meter: MeteringService,
        models: ModelService,
        agents: AgentService,
        mcp: McpService,
        resource_limits: ResourceLimitService,
    ) -> None:
        self.applications, self.access, self.meter = applications, access, meter
        self.models, self.agents, self.mcp = models, agents, mcp
        self.resource_limits = resource_limits

    async def detail(
        self, session: AsyncSession, principal: Principal, application_id: UUID
    ) -> ApplicationGovernanceDetail:
        row = await self.applications.require_governance(session, principal, application_id)
        owner_record = await self.access.identity.resource_owner(session, row.owner_id)
        owner = (
            await self.access.identity.principal_for_user(session, row.owner_id)
            if owner_record.state == 'active'
            else None
        )
        summary = await self.applications.governance_info(
            session,
            row,
            owner_name=(await self.access.identity.related_user_names(session, (row.owner_id,))).get(row.owner_id),
        )
        keys = await self.access.keys.governance_keys(session, application_id)
        usable = [key for key in keys if key.status in {'active', 'retiring'}]
        since = utcnow() - timedelta(days=7)
        requests = await summarize_public_requests(session, application_id, since)
        usage = await self.meter.application_governance_usage(session, application_id, since)
        last_called_at = max(
            (
                value
                for value in (requests.last_request_at, usage.last_invoked_at, *(key.last_used_at for key in keys))
                if value is not None
            ),
            default=None,
        )
        return ApplicationGovernanceDetail(
            application=summary,
            window_start=since,
            last_called_at=last_called_at,
            owner_account_active=owner_record.state == 'active',
            owner_can_invoke=owner is not None and has_capability(owner, 'developer', 'invoke'),
            usable_keys=len(usable),
            expired_keys=sum(key.status == 'expired' for key in keys),
            revoked_keys=sum(key.status == 'revoked' for key in keys),
            limits=self._limits(usable),
            requests=requests,
            usage=usage,
            authorizations=await self._authorizations(session, application_id, row.owner_id, owner, usable),
        )

    def _limits(self, keys: Sequence[KeyInfo]) -> ApplicationLimits:
        return ApplicationLimits(
            resource_rpm=LimitRange.of([self.resource_limits.effective_rpm(key.resource_rpm_limit) for key in keys]),
            rpm=LimitRange.of([key.rpm_limit for key in keys]),
            tpm=LimitRange.of([key.tpm_limit for key in keys]),
            concurrency=LimitRange.of([key.concurrency_limit for key in keys]),
            monthly_points=LimitRange.of([key.monthly_points_limit for key in keys]),
            monthly_budgets={
                currency: LimitRange.of([key.monthly_budget for key in keys if key.currency == currency])
                for currency in sorted({key.currency for key in keys if key.monthly_budget is not None})
            },
        )

    async def _authorizations(
        self,
        session: AsyncSession,
        application_id: UUID,
        owner_id: UUID,
        owner: Principal | None,
        keys: Sequence[KeyInfo],
    ) -> ApplicationAuthorizations:
        model_ids = {model for key in keys for model in key.model_ids}
        assistant_ids = {agent for key in keys for agent in key.agent_ids}
        tool_ids = {tool for key in keys for tool in key.mcp_tool_ids}
        knowledge: dict[UUID, set[str]] = {}
        for key in keys:
            for grant in key.resource_grants:
                if grant.kind == 'knowledge_base':
                    knowledge.setdefault(grant.resource_id, set()).update(grant.actions)

        assistants = await self.agents.application_configuration(session, owner_id, application_id, assistant_ids)
        related_model_ids = model_ids | {model_id for _, _, model_id, _ in assistants}
        model_details = await self.models.catalog.related_configuration(session, related_model_ids)
        ready_models = await self.models.bindings.available_ids(session, related_model_ids)
        tools = await self.mcp.publications.application_configuration(session, application_id, tool_ids)
        assistant_metadata = {
            agent_id: (name, model_details.get(model_id, (None, None))[0]) for agent_id, name, model_id, _ in assistants
        }
        ready_assistants = {
            agent_id for agent_id, _, model_id, enabled in assistants if enabled and model_id in ready_models
        }
        model_metadata = {id_: model_details[id_] for id_ in model_ids if id_ in model_details}
        return ApplicationAuthorizations(
            models=self._authorization_total(model_ids, ready_models, model_metadata),
            assistants=self._authorization_total(assistant_ids, ready_assistants, assistant_metadata),
            knowledge_bases=await self._knowledge_authorization(session, application_id, owner_id, owner, knowledge),
            mcp_tools=self._authorization_total(
                tool_ids,
                {tool_id for tool_id, _, available in tools if available},
                {tool_id: (name, None) for tool_id, name, _ in tools},
            ),
        )

    @staticmethod
    def _authorization_total(
        selected: set[UUID],
        available: set[UUID],
        metadata: Mapping[UUID, tuple[str | None, str | None]],
        actions: dict[UUID, set[str]] | None = None,
    ) -> AuthorizationTotal:
        items = []
        for identifier in selected | metadata.keys():
            name, model = metadata.get(identifier, (None, None))
            status: Literal['available', 'unavailable', 'not_granted'] = 'not_granted'
            if identifier in selected:
                status = 'available' if identifier in available else 'unavailable'
            items.append(
                AuthorizationItem(
                    id=identifier,
                    name=name,
                    model=model,
                    status=status,
                    actions=sorted(actions.get(identifier, set())) if actions is not None else [],
                )
            )
        items.sort(key=lambda item: (item.name is None, item.name or '', item.id))
        return AuthorizationTotal(configured=len(selected), unavailable=len(selected - available), items=items)

    async def _knowledge_authorization(
        self,
        session: AsyncSession,
        application_id: UUID,
        owner_id: UUID,
        owner: Principal | None,
        configured: dict[UUID, set[str]],
    ) -> AuthorizationTotal:
        grants = await self.access.grants.list(session, owner_id, application_id, 'knowledge_base')
        names: dict[UUID, tuple[str | None, str | None]] = dict.fromkeys(
            (grant.resource_id for grant in grants), (None, None)
        )
        owned = await self.access.knowledge.related_owned_names(
            session, {(owner_id, grant.resource_id) for grant in grants}
        )
        names.update({resource_id: (name, None) for (_, resource_id), name in owned.items()})
        available: set[UUID] = set()
        if owner is not None:
            for grant in grants:
                try:
                    facts = await self.access.domain_actions(
                        session, owner, 'knowledge_base', grant.resource_id, lock=False
                    )
                    if facts.ownership != grant.ownership:
                        continue
                    base = await self.access.knowledge.require(session, owner.personal(), grant.resource_id)
                except AppError as error:
                    if error.status_code != HTTPStatus.NOT_FOUND:
                        raise
                    continue
                names[grant.resource_id] = (base.name, None)
                if facts.actions.intersection(grant.actions, configured.get(grant.resource_id, set())):
                    available.add(grant.resource_id)
        return self._authorization_total(set(configured), available, names, configured)
