"""Private assistant history and effective SDK memory with one current configuration."""

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import or_, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from daip.modules.agents.contracts import AgentConfig, PlazaConfig
from daip.modules.agents.execution import AssistantExecutionSpec
from daip.modules.agents.orm import Agent, AgentRunAudit, AssistantConversation, AssistantTurn
from daip.modules.files.public import AttachmentSummary
from daip.modules.skills.public import SkillSelection, resolve_selection
from daip.runtime.contracts import RunStatus
from daip.runtime.orm import Run
from daip.shared.errors import AppError
from daip.shared.principal import Principal
from daip.shared.time import utcnow

PLAZA_HISTORY_PAGE_SIZE = 12
FAILED_INPUT_LIMIT = 8


class AssistantConversationInfo(BaseModel):
    id: UUID
    agent_id: UUID
    title: str
    version: int
    name: str
    description: str
    welcome_message: str
    created_at: datetime
    updated_at: datetime
    preparation_id: UUID | None = None
    memory_available: bool = True
    summary_used: bool = False
    plaza: bool = False
    archived: bool = False


class AssistantTurnInfo(BaseModel):
    id: UUID
    request_id: UUID
    sequence: int
    content: str
    attachments: list[AttachmentSummary] = Field(default_factory=list)
    run_id: UUID
    agent_name: str
    sources: list[dict[str, object]] = Field(default_factory=list)
    created_at: datetime


class AssistantApiTurn(BaseModel):
    sequence: int
    user_message: str
    assistant_message: str
    status: RunStatus
    created_at: datetime


class AssistantApiHistory(BaseModel):
    conversation: AssistantConversationInfo
    turns: list[AssistantApiTurn]
    next_before: int | None


@dataclass(frozen=True)
class CurrentAssistant:
    config: AgentConfig
    skills: SkillSelection
    skill_owner_id: UUID
    plaza_version: int | None = None
    source_owner_id: UUID | None = None
    allow_source_display: bool = False


@dataclass(frozen=True)
class AssistantConversationValue:
    info: AssistantConversationInfo
    config: AgentConfig
    skills: SkillSelection
    plaza_version: int | None = None


@dataclass(frozen=True)
class AssistantRunValue:
    agent_id: UUID
    owner_id: UUID
    config: AgentConfig
    skills: SkillSelection
    knowledge: list[dict[str, object]]
    execution: AssistantExecutionSpec
    checkpoint_id: str | None


class AssistantConversations:
    async def current(
        self,
        session: AsyncSession,
        principal: Principal,
        agent_id: UUID,
        *,
        lock: bool = False,
        plaza: bool = False,
        load_skills: bool = True,
    ) -> CurrentAssistant:
        query = select(Agent).where(Agent.id == agent_id, Agent.deleted_at.is_(None))
        if not plaza:
            query = query.where(Agent.owner_id == principal.id)
        if lock:
            query = query.with_for_update(read=True).execution_options(populate_existing=True)
        agent = await session.scalar(query)
        if plaza:
            if not agent or not agent.enabled or agent.plaza_config is None or agent.plaza_version is None:
                raise AppError('assistant_not_on_plaza', '此助手未上架或已下架', 404)
            published = PlazaConfig.model_validate(agent.plaza_config)
            if not published.includes(principal.department_id):
                raise AppError('assistant_not_on_plaza', '此助手未上架或已下架', 404)
            try:
                skills = (
                    await resolve_selection(session, agent.owner_id, published.skill_slugs)
                    if load_skills
                    else SkillSelection(())
                )
            except AppError as error:
                if error.code == 'skill_unavailable':
                    raise AppError(
                        'skill_unavailable', '该广场助手绑定的技能已停用或不可用，请联系发布者处理', 422
                    ) from error
                raise
            return CurrentAssistant(
                published.assistant_config(),
                skills,
                agent.owner_id,
                agent.plaza_version,
                agent.owner_id if published.allow_knowledge else None,
                published.allow_source_display,
            )
        if agent is None:
            raise AppError('agent_not_found', '智能助手不存在', 404)
        if not agent.enabled:
            raise AppError('assistant_disabled', '请先启用助手，再开始正式对话；配置页仍可调试', 409)
        config = AgentConfig.model_validate(agent.config)
        return CurrentAssistant(
            config, await resolve_selection(session, principal.id, config.skill_slugs), agent.owner_id
        )

    async def plaza_knowledge_owner(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: UUID,
        version: int,
        base_ids: list[UUID],
        *,
        lock: bool = False,
        display: bool = False,
    ) -> UUID:
        row = await self.authorize(session, principal, conversation_id)
        if not row.plaza:
            raise AppError('assistant_plaza_knowledge_revoked', '广场知识授权已变化，请新建对话', 409)
        published = await self.current(session, principal, row.agent_id, plaza=True, lock=lock, load_skills=False)
        if (
            published.plaza_version != version
            or published.source_owner_id is None
            or (display and not published.allow_source_display)
            or set(base_ids) != set(published.config.knowledge_base_ids)
        ):
            raise AppError('assistant_plaza_knowledge_revoked', '广场知识授权已变化，请新建对话', 409)
        return published.source_owner_id

    async def create(
        self,
        session: AsyncSession,
        principal: Principal,
        agent_id: UUID,
        request_id: UUID,
        *,
        plaza: bool = False,
        api_owner: tuple[UUID, str] | None = None,
    ) -> AssistantConversationInfo:
        key = int.from_bytes(hashlib.sha256(principal.id.bytes + request_id.bytes).digest()[:8], 'big', signed=True)
        await session.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': key})
        existing = await session.scalar(
            select(AssistantConversation).where(
                AssistantConversation.owner_id == principal.id, AssistantConversation.create_request_id == request_id
            )
        )
        if existing is not None:
            if existing.deleted_at is not None:
                raise AppError('assistant_conversation_not_found', '助手对话不存在', 404)
            existing_api = (existing.api_application_id, existing.api_user) if existing.api_application_id else None
            if existing.agent_id != agent_id or existing.plaza != plaza or existing_api != api_owner:
                raise AppError('idempotency_conflict', '此创建标识已用于其他助手', 409)
            return await self.info(session, existing)
        current = await self.current(session, principal, agent_id, lock=True, plaza=plaza, load_skills=not plaza)
        row = AssistantConversation(
            id=request_id if api_owner else uuid4(),
            owner_id=principal.id,
            agent_id=agent_id,
            create_request_id=request_id,
            api_application_id=api_owner[0] if api_owner else None,
            api_user=api_owner[1] if api_owner else None,
            plaza=plaza,
            config=current.config.model_dump(mode='json'),
            skills=TypeAdapter(SkillSelection).dump_python(current.skills, mode='json'),
        )
        session.add(row)
        await session.flush()
        return await self.info(session, row)

    async def receipt_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        agent_id: UUID,
        create_id: UUID,
        conversation_id: UUID | None,
        plaza: bool,
    ) -> UUID | None:
        lookup = (
            AssistantConversation.id == conversation_id
            if conversation_id is not None
            else AssistantConversation.create_request_id == create_id
        )
        found = await session.scalar(
            select(AssistantConversation.id).where(
                lookup,
                AssistantConversation.api_application_id.is_(None),
                AssistantConversation.owner_id == principal.id,
                AssistantConversation.agent_id == agent_id,
                AssistantConversation.plaza == plaza,
                AssistantConversation.deleted_at.is_(None),
            )
        )
        if found is None and conversation_id is not None:
            raise AppError('assistant_conversation_not_found', '助手对话不存在', 404)
        return found

    async def has_turn_request(
        self, session: AsyncSession, principal: Principal, conversation_id: UUID, request_id: UUID
    ) -> bool:
        return (
            await session.scalar(
                select(AssistantTurn.id).where(
                    AssistantTurn.owner_id == principal.id,
                    AssistantTurn.conversation_id == conversation_id,
                    AssistantTurn.request_id == request_id,
                )
            )
            is not None
        )

    async def list_conversations(
        self,
        session: AsyncSession,
        principal: Principal,
        agent_id: UUID,
        *,
        before: UUID | None = None,
        plaza: bool = False,
        archived: bool = False,
        api_owner: tuple[UUID, str] | None = None,
    ) -> list[AssistantConversationInfo]:
        ownership = (
            (AssistantConversation.api_application_id == api_owner[0], AssistantConversation.api_user == api_owner[1])
            if api_owner
            else (AssistantConversation.api_application_id.is_(None),)
        )
        owned = select(AssistantConversation).where(
            AssistantConversation.owner_id == principal.id,
            AssistantConversation.agent_id == agent_id,
            AssistantConversation.plaza == plaza,
            *ownership,
        )
        query = owned.where(AssistantConversation.deleted_at.is_(None), AssistantConversation.archived == archived)
        if before is not None:
            cursor = await session.scalar(owned.where(AssistantConversation.id == before))
            if cursor is None:
                raise AppError('assistant_conversation_not_found', '助手对话不存在', 404)
            query = query.where(
                tuple_(AssistantConversation.created_at, AssistantConversation.id) < (cursor.created_at, before)
            )
        rows = await session.scalars(
            query.order_by(AssistantConversation.created_at.desc(), AssistantConversation.id.desc()).limit(50)
        )
        return [await self.info(session, row) for row in rows]

    async def plaza_history(
        self, session: AsyncSession, principal: Principal, *, before: UUID | None = None
    ) -> list[AssistantConversationInfo]:
        owned = select(AssistantConversation).where(
            AssistantConversation.owner_id == principal.id, AssistantConversation.plaza.is_(True)
        )
        query = owned.where(AssistantConversation.deleted_at.is_(None), AssistantConversation.archived.is_(False))
        if before is not None:
            cursor = await session.scalar(owned.where(AssistantConversation.id == before))
            if cursor is None:
                raise AppError('assistant_conversation_not_found', '助手对话不存在', 404)
            query = query.where(
                tuple_(AssistantConversation.created_at, AssistantConversation.id) < (cursor.created_at, before)
            )
        rows = await session.scalars(
            query.order_by(AssistantConversation.created_at.desc(), AssistantConversation.id.desc()).limit(
                PLAZA_HISTORY_PAGE_SIZE
            )
        )
        return [await self.info(session, row) for row in rows]

    async def require(
        self,
        session: AsyncSession,
        principal: Principal,
        agent_id: UUID,
        conversation_id: UUID,
        *,
        lock: bool = False,
        api_owner: tuple[UUID, str] | None = None,
    ) -> AssistantConversationValue:
        row = await self.authorize(session, principal, conversation_id, lock=lock, api=api_owner is not None)
        if row.agent_id != agent_id or (api_owner is not None and (row.api_application_id, row.api_user) != api_owner):
            raise AppError('assistant_conversation_not_found', '助手对话不存在', 404)
        config = await self._current_or_saved_config(session, row)
        info = await self.info(session, row, config=config)
        # Reads do not require executable skills. Admission resolves and freezes them explicitly.
        return AssistantConversationValue(info, config, SkillSelection(()))

    async def turns(
        self, session: AsyncSession, conversation_id: UUID, *, before: int | None = None, limit: int = 50
    ) -> list[AssistantTurnInfo]:
        query = select(AssistantTurn).where(AssistantTurn.conversation_id == conversation_id)
        if before is not None:
            query = query.where(AssistantTurn.sequence < before)
        rows = await session.scalars(query.order_by(AssistantTurn.sequence.desc()).limit(limit))
        return [AssistantTurnInfo.model_validate(row, from_attributes=True) for row in reversed(list(rows))]

    async def failed_user_inputs(
        self, session: AsyncSession, conversation: AssistantConversation, after: int, before: int
    ) -> list[tuple[UUID, str]]:
        rows = await session.execute(
            select(AssistantTurn.request_id, AssistantTurn.content)
            .join(Run, Run.id == AssistantTurn.run_id)
            .where(
                AssistantTurn.conversation_id == conversation.id,
                AssistantTurn.owner_id == conversation.owner_id,
                AssistantTurn.sequence > after,
                AssistantTurn.sequence < before,
                Run.owner_id == conversation.owner_id,
                Run.status.in_(('failed', 'interrupted')),
            )
            .order_by(AssistantTurn.sequence.desc())
            .limit(FAILED_INPUT_LIMIT)
        )
        return list(rows.tuples())

    async def add_turn(  # noqa: PLR0913 - frozen turn data and its ownership context
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: UUID,
        request_id: UUID,
        content: str,
        run_id: UUID,
        sequence: int,
        sources: list[dict[str, object]],
        agent_name: str,
        attachments: tuple[AttachmentSummary, ...] = (),
        *,
        api: bool = False,
    ) -> None:
        row = await self.authorize(session, principal, conversation_id, api=api)
        session.add(
            AssistantTurn(
                conversation_id=conversation_id,
                owner_id=principal.id,
                request_id=request_id,
                sequence=sequence,
                agent_name=agent_name,
                content=content,
                attachments=[item.model_dump(mode='json') for item in attachments],
                run_id=run_id,
                sources=sources,
            )
        )
        if sequence == 1 and row.title == '新对话':
            row.title = content.strip()[:80]
        row.version += 1
        row.updated_at = utcnow()
        await session.flush()

    async def conversation_ids(
        self, session: AsyncSession, agent_id: UUID, *, personal_only: bool = False
    ) -> list[UUID]:
        return list(
            await session.scalars(
                select(AssistantConversation.id).where(
                    AssistantConversation.agent_id == agent_id,
                    AssistantConversation.deleted_at.is_(None),
                    *([AssistantConversation.plaza.is_(False)] if personal_only else []),
                )
            )
        )

    async def turn_for_run(self, session: AsyncSession, principal: Principal, run_id: UUID) -> AssistantTurnInfo:
        turn = await session.scalar(
            select(AssistantTurn)
            .join(AssistantConversation, AssistantConversation.id == AssistantTurn.conversation_id)
            .where(
                AssistantTurn.run_id == run_id,
                AssistantTurn.owner_id == principal.id,
                AssistantConversation.api_application_id.is_(None),
            )
        )
        if turn is None:
            raise AppError('assistant_conversation_not_found', '助手对话不存在', 404)
        return AssistantTurnInfo.model_validate(turn, from_attributes=True)

    async def snapshot(self, session: AsyncSession, run_id: UUID) -> AssistantRunValue:
        row = await session.get(AgentRunAudit, run_id)
        if row is None or row.execution is None:
            raise AppError('assistant_execution_unavailable', '本次助手调用缺少正式执行快照，请重新发送', 409)
        return AssistantRunValue(
            row.agent_id,
            row.owner_id,
            AgentConfig.model_validate(row.config),
            TypeAdapter(SkillSelection).validate_python({'revisions': row.skills}),
            row.knowledge,
            AssistantExecutionSpec.model_validate(row.execution),
            row.checkpoint_id,
        )

    async def authorize(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: UUID,
        *,
        lock: bool = False,
        api: bool = False,
    ) -> AssistantConversation:
        query = select(AssistantConversation).where(
            AssistantConversation.id == conversation_id,
            AssistantConversation.owner_id == principal.id,
            AssistantConversation.deleted_at.is_(None),
            AssistantConversation.api_application_id.is_not(None)
            if api
            else AssistantConversation.api_application_id.is_(None),
        )
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        row = await session.scalar(query)
        if row is None:
            raise AppError('assistant_conversation_not_found', '助手对话不存在', 404)
        return row

    async def change(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: UUID,
        expected_version: int,
        *,
        title: str | None = None,
        archived: bool | None = None,
        remove: bool = False,
        api_owner: tuple[UUID, str] | None = None,
    ) -> None:
        row = await self.authorize(session, principal, conversation_id, lock=True, api=api_owner is not None)
        if api_owner is not None and (row.api_application_id, row.api_user) != api_owner:
            raise AppError('assistant_conversation_not_found', '助手对话不存在', 404)
        if row.version != expected_version:
            raise AppError('assistant_conversation_changed', '会话已更新，请刷新历史记录后重试', 409)
        if remove:
            row.deleted_at = utcnow()
        else:
            if title is not None:
                row.title = title
            if archived is not None:
                row.archived = archived
        row.version += 1
        row.updated_at = utcnow()
        await session.flush()

    async def turn_attachments(
        self, session: AsyncSession, conversation_id: UUID, run_id: UUID
    ) -> list[AttachmentSummary]:
        attachments = await session.scalar(
            select(AssistantTurn.attachments).where(
                AssistantTurn.conversation_id == conversation_id, AssistantTurn.run_id == run_id
            )
        )
        if attachments is None:
            raise AppError('assistant_conversation_not_found', '助手对话不存在', 404)
        return [AttachmentSummary.model_validate(item) for item in attachments]

    async def finish(
        self, session: AsyncSession, run_id: UUID, result: dict[str, object] | None, *, accepted: bool
    ) -> None:
        audit = await session.get(AgentRunAudit, run_id)
        if audit is None or audit.execution is None or result is None:
            return
        metadata = AssistantExecutionSpec.model_validate(audit.execution).completed(result)
        audit.execution = metadata.model_dump(mode='json')
        audit.checkpoint_id = metadata.completion.checkpoint_id if metadata.completion else None
        turn = await session.scalar(select(AssistantTurn).where(AssistantTurn.run_id == run_id))
        if turn is None:
            return
        row = await self.authorize(
            session,
            Principal(audit.owner_id, '', False),
            turn.conversation_id,
            lock=True,
            api=metadata.api_conversation_id is not None,
        )
        latest = await self.turns(session, row.id, limit=1)
        if (
            accepted
            and audit.checkpoint_id
            and latest
            and latest[0].run_id == run_id
            and turn.sequence == metadata.sequence
            and row.checkpoint_id == metadata.expected_head
            and row.memory_run_id == metadata.base_run_id
        ):
            row.checkpoint_id, row.memory_run_id = audit.checkpoint_id, run_id

    @staticmethod
    async def _current_or_saved_config(session: AsyncSession, row: AssistantConversation) -> AgentConfig:
        agent = await session.get(Agent, row.agent_id)
        if agent and agent.deleted_at is None:
            config = agent.plaza_config if row.plaza else agent.config
            if config is not None:
                return (
                    PlazaConfig.model_validate(config).assistant_config()
                    if row.plaza
                    else AgentConfig.model_validate(config)
                )
        return AgentConfig.model_validate(row.config)

    async def info(
        self, session: AsyncSession, row: AssistantConversation, *, config: AgentConfig | None = None
    ) -> AssistantConversationInfo:
        if row.plaza:
            config = AgentConfig.model_validate(row.config)
        elif config is None:
            config = await self._current_or_saved_config(session, row)
        summary_used = False
        if row.memory_run_id:
            frozen = await self.snapshot(session, row.memory_run_id)
            summary_used = frozen.execution.summary_used
        return AssistantConversationInfo(
            id=row.id,
            agent_id=row.agent_id,
            title=row.title,
            version=row.version,
            name=config.name,
            description=config.description,
            welcome_message=config.welcome_message,
            created_at=row.created_at,
            updated_at=row.updated_at,
            memory_available=row.runtime_version == 1,
            summary_used=summary_used,
            plaza=row.plaza,
            archived=row.archived,
        )

    async def deleted_checkpoints(self, session: AsyncSession) -> list[tuple[UUID, UUID]]:
        return list(
            (
                await session.execute(
                    select(AssistantConversation.id, AssistantConversation.owner_id)
                    .where(
                        AssistantConversation.deleted_at.is_not(None),
                        or_(
                            AssistantConversation.checkpoint_cleanup_after.is_(None),
                            AssistantConversation.checkpoint_cleanup_after <= utcnow(),
                        ),
                    )
                    .order_by(
                        AssistantConversation.checkpoint_cleanup_after.asc().nullsfirst(), AssistantConversation.id
                    )
                    .limit(25)
                )
            ).tuples()
        )

    async def cleanup_state(
        self, session: AsyncSession, conversation_id: UUID, owner_id: UUID, *, cleaned: bool = False
    ) -> bool:
        row = await session.scalar(
            select(AssistantConversation)
            .where(
                AssistantConversation.id == conversation_id,
                AssistantConversation.owner_id == owner_id,
                AssistantConversation.deleted_at.is_not(None),
            )
            .with_for_update()
        )
        if row is None or (not cleaned and row.checkpoint_cleanup_after and row.checkpoint_cleanup_after > utcnow()):
            return False
        row.checkpoint_cleanup_after = utcnow() + (timedelta(hours=1) if cleaned else timedelta(minutes=1))
        if cleaned:
            row.checkpoint_id, row.memory_run_id = None, None
        return True
