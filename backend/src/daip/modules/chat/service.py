import hashlib
import json
from collections.abc import Sequence
from datetime import datetime
from typing import Literal, cast
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, defer

from daip.modules.chat.context_policy import ContextTurn
from daip.modules.chat.contracts import (
    ChatGenerationConfig,
    ChatRequestContext,
    ConversationInfo,
    MessageHistory,
    MessageInfo,
    RegenerationTarget,
    SkillSnapshot,
)
from daip.modules.chat.orm import ChatMessage, Conversation
from daip.modules.files.public import AttachmentSummary, PreparedAttachment
from daip.modules.models.public import ModelImage, ModelMessage
from daip.runtime.orm import Run
from daip.runtime.runs import ACTIVE_STATUSES, CHAT_RESULT_TYPES
from daip.shared.errors import AppError
from daip.shared.principal import Principal
from daip.shared.references import ResourceReference
from daip.shared.time import utcnow

MAX_VISIBLE_MESSAGE_ROWS = 200
# Generation 1 is the original reply; at most 99 new versions may follow it.
MAX_REPLY_GENERATIONS = 100
INCOMPLETE_RUN_STATUSES = ('failed', 'cancelled', 'interrupted')


def _incomplete_reason(
    status: str, finish_reason: str | None
) -> Literal['failed', 'cancelled', 'interrupted', 'length'] | None:
    if status == 'failed':
        return 'failed'
    if status == 'cancelled':
        return 'cancelled'
    if status == 'interrupted':
        return 'interrupted'
    return 'length' if status == 'completed' and finish_reason == 'length' else None


class ChatService:
    async def unread_results(self, session: AsyncSession, owner_id: UUID) -> list[tuple[UUID, UUID]]:
        rows = await session.execute(
            select(Run.resource_id, Run.id)
            .join(Conversation, Conversation.id == Run.resource_id)
            .where(
                Run.owner_id == owner_id,
                Run.resource_type.in_(CHAT_RESULT_TYPES),
                Run.unread_result.is_(True),
                Conversation.owner_id == owner_id,
                Conversation.deleted_at.is_(None),
            )
        )
        return list(rows.tuples())

    async def skill_references(
        self,
        session: AsyncSession,
        slug: str,
        *,
        owner_id: UUID,
        skill_ids: tuple[UUID, ...] = (),
    ) -> list[ResourceReference]:
        rows = await session.execute(
            select(Conversation, Run.status)
            .join(ChatMessage, ChatMessage.conversation_id == Conversation.id)
            .join(Run, Run.id == ChatMessage.run_id)
            .where(
                Run.status.in_(('pending', *ACTIVE_STATUSES)),
                Conversation.owner_id == owner_id,
                ChatMessage.skill_snapshots.contains([{'slug': slug}]),
            )
            .distinct()
            .order_by(Conversation.id)
        )
        return [ResourceReference('chat', row.id, row.title, status, row.owner_id, '/chat') for row, status in rows]

    async def create(self, session: AsyncSession, principal: Principal, title: str = '新对话') -> ConversationInfo:
        row = Conversation(owner_id=principal.id, title=title)
        session.add(row)
        await session.flush()
        return self._conversation(row)

    async def list_conversations(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        archived: bool = False,
        search: str = '',
        after: tuple[datetime, UUID] | None = None,
        limit: int = 100,
    ) -> list[ConversationInfo]:
        activity = func.coalesce(
            select(func.max(ChatMessage.created_at))
            .where(ChatMessage.conversation_id == Conversation.id)
            .correlate(Conversation)
            .scalar_subquery(),
            Conversation.created_at,
        )
        query = select(Conversation, activity.label('last_activity_at')).where(
            Conversation.owner_id == principal.id,
            Conversation.deleted_at.is_(None),
            Conversation.archived.is_(archived),
        )
        if search:
            literal = search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            query = query.where(Conversation.title.ilike(f'%{literal}%', escape='\\'))
        if after:
            timestamp, identifier = after
            query = query.where(or_(activity < timestamp, and_(activity == timestamp, Conversation.id < identifier)))
        rows = await session.execute(query.order_by(activity.desc(), Conversation.id.desc()).limit(limit))
        return [self._conversation(row).model_copy(update={'last_activity_at': updated}) for row, updated in rows]

    async def require_conversation(
        self, session: AsyncSession, principal: Principal, conversation_id: UUID, *, lock: bool = False
    ) -> ConversationInfo:
        query = select(Conversation).where(
            Conversation.id == conversation_id, Conversation.owner_id == principal.id, Conversation.deleted_at.is_(None)
        )
        if lock:
            query = query.with_for_update()
        row = await session.scalar(query)
        if row is None:
            raise AppError('conversation_not_found', '对话不存在', 404)
        return self._conversation(row)

    async def message_history(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: UUID,
        *,
        before: tuple[datetime, UUID] | None = None,
        limit: int = 100,
    ) -> MessageHistory:
        await self.require_conversation(session, principal, conversation_id)
        reply = aliased(ChatMessage)
        candidates = await session.execute(
            select(
                ChatMessage.id,
                ChatMessage.run_id,
                func.count(reply.id),
                ChatMessage.created_at,
                func.count(reply.id).filter(reply.run_id == ChatMessage.run_id),
            )
            .outerjoin(
                reply,
                and_(
                    reply.conversation_id == conversation_id,
                    reply.role == 'assistant',
                    or_(
                        reply.reply_to_message_id == ChatMessage.id,
                        and_(reply.reply_to_message_id.is_(None), reply.run_id == ChatMessage.run_id),
                    ),
                ),
            )
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.role == 'user',
                or_(
                    ChatMessage.created_at < before[0],
                    and_(ChatMessage.created_at == before[0], ChatMessage.id < before[1]),
                )
                if before
                else true(),
            )
            .group_by(ChatMessage.id)
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(limit + 1)
        )
        candidate_rows = candidates.all()
        question_ids: list[UUID] = []
        run_ids: list[UUID] = []
        size = 0
        for question_id, run_id, reply_count, _created, original_reply_count in candidate_rows[:limit]:
            # Leave room for an original partial reply recovered from its Run.
            cost = 1 + reply_count + int(original_reply_count == 0)
            if size + cost > MAX_VISIBLE_MESSAGE_ROWS:
                if not question_ids:
                    raise AppError('conversation_history_too_large', '当前问题的回复版本超过读取上限', 409)
                break
            question_ids.append(question_id)
            run_ids.append(run_id)
            size += cost
        if not question_ids:
            return MessageHistory(items=[])
        rows = (
            await session.execute(
                select(ChatMessage, Run.status, Run.finish_reason)
                .join(Run, Run.id == ChatMessage.run_id)
                .where(
                    ChatMessage.conversation_id == conversation_id,
                    or_(
                        ChatMessage.id.in_(question_ids),
                        ChatMessage.reply_to_message_id.in_(question_ids),
                        ChatMessage.run_id.in_(run_ids),
                    ),
                )
                .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            )
        ).all()
        questions_by_run = {row.run_id: row.id for row, _, _ in rows if row.role == 'user'}
        original_replies = {row.run_id for row, _, _ in rows if row.role == 'assistant'}
        missing_runs = [
            row.run_id
            for row, status, _ in rows
            if row.role == 'user' and status in INCOMPLETE_RUN_STATUSES and row.run_id not in original_replies
        ]
        partials = {}
        if missing_runs:
            partials = {
                run.id: run
                for run in (
                    await session.execute(
                        select(Run.id, Run.text, Run.reasoning, Run.status, Run.finish_reason).where(
                            Run.id.in_(missing_runs),
                            Run.owner_id == principal.id,
                            Run.resource_id == conversation_id,
                            Run.resource_type == 'chat',
                            Run.status.in_(INCOMPLETE_RUN_STATUSES),
                            or_(Run.text != '', Run.reasoning != ''),
                        )
                    )
                ).all()
            }
        missing_without_reply = set(missing_runs).difference(partials)
        items = []
        for row, status, finish_reason in reversed(rows):
            message = self._message(row, questions_by_run.get(row.run_id))
            if row.role == 'assistant':
                message.incomplete_reason = _incomplete_reason(status, finish_reason)
            if row.run_id in missing_without_reply and status in ('failed', 'interrupted'):
                message.incomplete_reason = _incomplete_reason(status, finish_reason)
            items.append(message)
            if row.role == 'user' and (run := partials.get(row.run_id)) is not None:
                items.append(
                    message.model_copy(
                        update={
                            'id': run.id,
                            'role': 'assistant',
                            'content': run.text,
                            'reasoning': run.reasoning,
                            'attachments': [],
                            'skill_snapshots': [],
                            'reply_to_message_id': row.id,
                            'is_complete': False,
                            'incomplete_reason': _incomplete_reason(run.status, run.finish_reason),
                        }
                    )
                )
        position = candidate_rows[len(question_ids) - 1]
        return MessageHistory(
            items=items,
            next_before=(position[3], position[0]) if len(candidate_rows) > len(question_ids) else None,
        )

    async def messages(self, session: AsyncSession, principal: Principal, conversation_id: UUID) -> list[MessageInfo]:
        return (await self.message_history(session, principal, conversation_id)).items

    async def previous_interrupted_question(
        self, session: AsyncSession, principal: Principal, conversation_id: UUID, answered: UUID | None
    ) -> tuple[UUID, str] | None:
        regenerated = aliased(ChatMessage)
        regenerated_run = aliased(Run)
        has_partial_retry = (
            select(regenerated.id)
            .join(regenerated_run, regenerated.run_id == regenerated_run.id)
            .where(
                regenerated.conversation_id == conversation_id,
                regenerated.reply_to_message_id == ChatMessage.id,
                regenerated.role == 'assistant',
                or_(
                    regenerated_run.status.in_(INCOMPLETE_RUN_STATUSES),
                    and_(regenerated_run.status == 'completed', regenerated_run.finish_reason == 'length'),
                ),
                or_(regenerated.content != '', regenerated.reasoning != ''),
            )
            .correlate(ChatMessage)
            .exists()
        )
        latest = (
            await session.execute(
                select(
                    ChatMessage.id,
                    ChatMessage.content,
                    or_(
                        and_(
                            or_(
                                Run.status.in_(INCOMPLETE_RUN_STATUSES),
                                and_(Run.status == 'completed', Run.finish_reason == 'length'),
                            ),
                            or_(Run.text != '', Run.reasoning != ''),
                        ),
                        has_partial_retry,
                    ),
                )
                .join(Run, Run.id == ChatMessage.run_id)
                .join(Conversation, Conversation.id == ChatMessage.conversation_id)
                .where(
                    ChatMessage.conversation_id == conversation_id,
                    ChatMessage.role == 'user',
                    Conversation.owner_id == principal.id,
                )
                .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
                .limit(1)
            )
        ).first()
        if latest is None:
            return None
        identifier, content, has_partial_reply = latest
        if identifier == answered or not has_partial_reply or not content.strip():
            return None
        return identifier, content

    @staticmethod
    def _message(row: ChatMessage, question_id: UUID | None = None) -> MessageInfo:
        generation_config = None
        # Old selection contexts did not record these controls. Only an explicit
        # user-selection snapshot can describe a user's system prompt.
        context = row.request_context or {}
        if {'system_prompt', 'temperature', 'max_output_tokens'} <= context.keys():
            try:
                generation_config = ChatGenerationConfig.model_validate(
                    {key: context[key] for key in ('model_id', 'system_prompt', 'temperature', 'max_output_tokens')}
                )
            except (KeyError, ValidationError):
                pass
        return MessageInfo(
            generation_config=generation_config,
            attachments=[AttachmentSummary.model_validate(value) for value in row.attachments],
            id=row.id,
            role=cast("Literal['user', 'assistant']", row.role),
            content=row.content,
            reasoning=row.reasoning,
            run_id=row.run_id,
            created_at=row.created_at,
            skill_snapshots=[SkillSnapshot.model_validate(value) for value in row.skill_snapshots],
            reply_to_message_id=(row.reply_to_message_id or question_id) if row.role == 'assistant' else None,
            generation_index=row.generation_index or 1,
            is_complete=row.is_complete,
        )

    async def _context_rows(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: UUID,
        *,
        exclude_question_id: UUID | None = None,
        load_inputs: bool = True,
    ) -> tuple[ChatMessage, ...]:
        question_query = (
            select(ChatMessage.id, ChatMessage.run_id)
            .join(Conversation)
            .where(
                ChatMessage.conversation_id == conversation_id,
                Conversation.owner_id == principal.id,
                ChatMessage.role == 'user',
                ChatMessage.is_complete.is_(True),
            )
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
        )
        if exclude_question_id is not None:
            question_query = question_query.where(ChatMessage.id != exclude_question_id)
        questions = question_query.cte('context_questions')
        reply = aliased(ChatMessage)
        latest_reply = (
            select(reply.id)
            .where(
                reply.conversation_id == conversation_id,
                reply.role == 'assistant',
                reply.is_complete.is_(True),
                func.length(func.trim(reply.content)) > 0,
                select(Run.id)
                .where(
                    Run.id == reply.run_id,
                    Run.status == 'completed',
                    or_(Run.finish_reason == 'stop', Run.finish_reason.is_(None)),
                )
                .exists(),
                or_(reply.reply_to_message_id == questions.c.id, reply.run_id == questions.c.run_id),
            )
            .order_by(reply.generation_index.desc(), reply.created_at.desc(), reply.id.desc())
            .limit(1)
            .correlate(questions)
            .scalar_subquery()
        )
        rows = list(
            await session.scalars(
                select(ChatMessage)
                .options(
                    defer(ChatMessage.reasoning), *(() if load_inputs else (defer(ChatMessage.attachment_inputs),))
                )
                .where(
                    ChatMessage.conversation_id == conversation_id,
                    ChatMessage.is_complete.is_(True),
                    or_(
                        ChatMessage.id.in_(select(questions.c.id)),
                        ChatMessage.id.in_(select(latest_reply).select_from(questions)),
                    ),
                )
                .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            )
        )
        ordered = list(reversed(rows))
        question_ids = {row.run_id: row.id for row in ordered if row.role == 'user'}
        latest: dict[UUID, ChatMessage] = {}
        for row in ordered:
            if row.role == 'assistant':
                question_id = row.reply_to_message_id or question_ids.get(row.run_id)
                if question_id is not None and (
                    question_id not in latest
                    or (row.generation_index or 1) >= (latest[question_id].generation_index or 1)
                ):
                    latest[question_id] = row
        context: list[ChatMessage] = []
        for row in ordered:
            if row.role == 'user' and row.id != exclude_question_id and row.id in latest:
                context.extend((row, latest[row.id]))
        return tuple(context)

    @staticmethod
    def _turn(question: ChatMessage, reply: ChatMessage, *, load_inputs: bool) -> ContextTurn:
        attachments = [
            AttachmentSummary.model_validate(value) for row in (question, reply) for value in row.attachments
        ]
        # This canonical source digest deliberately uses original message/attachment
        # metadata in both lightweight and hydrated reads; extracted text/images do
        # not change its meaning. Files are reauthorized against their frozen SHA.
        digest = hashlib.sha256(
            json.dumps(
                [question.content, reply.content, question.attachments, reply.attachments],
                ensure_ascii=False,
                sort_keys=True,
                separators=(',', ':'),
            ).encode()
        ).hexdigest()
        return ContextTurn(
            question_id=question.id,
            reply_id=reply.id,
            question=ChatService.context_message(question) if load_inputs else ModelMessage('user', question.content),
            reply=ChatService.context_message(reply) if load_inputs else ModelMessage('assistant', reply.content),
            generation_index=reply.generation_index or 1,
            file_refs=tuple((item.file_id, item.sha256) for item in attachments),
            source_digest=digest,
        )

    async def context_turns(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: UUID,
        *,
        exclude_question_id: UUID | None = None,
        load_inputs: bool = True,
    ) -> tuple[ContextTurn, ...]:
        rows = await self._context_rows(
            session,
            principal,
            conversation_id,
            exclude_question_id=exclude_question_id,
            load_inputs=load_inputs,
        )
        return tuple(
            self._turn(question, reply, load_inputs=load_inputs)
            for question, reply in zip(rows[::2], rows[1::2], strict=True)
        )

    async def regeneration_skill_snapshots(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: UUID,
        run_id: UUID,
    ) -> list[SkillSnapshot]:
        raw = await session.scalar(
            select(ChatMessage.skill_snapshots)
            .join(Conversation)
            .where(
                Conversation.owner_id == principal.id,
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.run_id == run_id,
                ChatMessage.role == 'assistant',
                ChatMessage.generation_index > 1,
            )
            .limit(1)
        )
        return [SkillSnapshot.model_validate(item) for item in (raw or [])]

    async def add_user_message(
        self,
        session: AsyncSession,
        *,
        conversation_id: UUID,
        run_id: UUID,
        content: str,
        skill_snapshots: Sequence[SkillSnapshot] = (),
        attachments: Sequence[PreparedAttachment] = (),
        request_context: ChatRequestContext | None = None,
    ) -> None:
        row = ChatMessage(
            conversation_id=conversation_id,
            run_id=run_id,
            role='user',
            content=content,
            attachments=[value.summary.model_dump(mode='json') for value in attachments],
            attachment_inputs=[value.model_dump(mode='json') for value in attachments],
            skill_snapshots=[value.model_dump(mode='json') for value in skill_snapshots],
            request_context=request_context.model_dump(mode='json') if request_context else {},
        )
        session.add(row)
        await session.execute(
            update(Conversation)
            .where(
                Conversation.id == conversation_id,
                Conversation.title == '新对话',
            )
            .values(title=content[:30])
        )

    async def complete(
        self, session: AsyncSession, *, conversation_id: UUID, run_id: UUID, content: str, reasoning: str = ''
    ) -> None:
        assistant = await session.scalar(
            select(ChatMessage).where(ChatMessage.run_id == run_id, ChatMessage.role == 'assistant')
        )
        await session.execute(update(ChatMessage).where(ChatMessage.run_id == run_id).values(is_complete=True))
        if assistant is not None:
            assistant.content, assistant.reasoning, assistant.is_complete = content, reasoning, True
            if assistant.reply_to_message_id is not None:
                await session.execute(
                    update(ChatMessage).where(ChatMessage.id == assistant.reply_to_message_id).values(is_complete=True)
                )
            return
        question = await session.scalar(
            select(ChatMessage).where(ChatMessage.run_id == run_id, ChatMessage.role == 'user')
        )
        session.add(
            ChatMessage(
                conversation_id=conversation_id,
                run_id=run_id,
                role='assistant',
                content=content,
                reasoning=reasoning,
                request_context=question.request_context if question else {},
                reply_to_message_id=question.id if question else None,
                is_complete=True,
            )
        )

    async def project_incomplete(self, session: AsyncSession, *, run_id: UUID, content: str, reasoning: str) -> None:
        """Only regeneration already has a durable assistant before completion."""
        await session.execute(
            update(ChatMessage)
            .where(ChatMessage.run_id == run_id, ChatMessage.role == 'assistant', ChatMessage.is_complete.is_(False))
            .values(content=content, reasoning=reasoning)
        )

    async def regeneration_target(
        self, session: AsyncSession, principal: Principal, conversation_id: UUID, message_id: UUID
    ) -> RegenerationTarget:
        conversation = await self.require_conversation(session, principal, conversation_id)
        if conversation.archived:
            raise AppError('conversation_archived', '已归档对话不能重新生成', 409)
        target = await session.scalar(
            select(ChatMessage).where(
                ChatMessage.id == message_id,
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.role.in_(('assistant', 'user')),
            )
        )
        original_partial = target is None
        if original_partial:
            target = await session.scalar(
                select(ChatMessage)
                .join(Run, Run.id == ChatMessage.run_id)
                .where(
                    ChatMessage.run_id == message_id,
                    ChatMessage.conversation_id == conversation_id,
                    ChatMessage.role == 'user',
                    Run.owner_id == principal.id,
                    Run.resource_id == conversation_id,
                    Run.resource_type == 'chat',
                    Run.status.in_(INCOMPLETE_RUN_STATUSES),
                    or_(Run.text != '', Run.reasoning != ''),
                )
            )
        if target is None:
            raise AppError('message_not_found', '回复不存在', 404)
        latest = await session.scalar(
            select(ChatMessage)
            .where(ChatMessage.conversation_id == conversation_id, ChatMessage.role == 'user')
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(1)
        )
        if (
            latest is None
            or (
                target.id
                if target.role == 'user'
                else target.reply_to_message_id or (latest.id if target.run_id == latest.run_id else None)
            )
            != latest.id
        ):
            raise AppError('regeneration_not_latest', '只能重新生成最新一轮回复', 409)
        if (
            target.role == 'user'
            and not original_partial
            and not await self._unanswered_terminal_question(session, principal, conversation_id, target)
        ):
            raise AppError('regeneration_unavailable', '此问题已有回复或仍在运行，请刷新会话后重试', 409)
        versions = await session.scalars(
            select(ChatMessage.generation_index).where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.role == 'assistant',
                or_(ChatMessage.reply_to_message_id == latest.id, ChatMessage.run_id == latest.run_id),
            )
        )
        next_generation_index = max(versions, default=1) + 1
        if next_generation_index > MAX_REPLY_GENERATIONS:
            raise AppError('regeneration_limit_reached', '每个问题最多保留100个回复版本（含原回复）', 409)
        return RegenerationTarget(
            context_run_id=target.run_id,
            message_id=target.id,
            question=self._message(latest),
            request_context=latest.request_context,
            next_generation_index=next_generation_index,
        )

    async def _unanswered_terminal_question(
        self, session: AsyncSession, principal: Principal, conversation_id: UUID, question: ChatMessage
    ) -> bool:
        replies = select(ChatMessage.id).where(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.role == 'assistant',
            or_(ChatMessage.reply_to_message_id == question.id, ChatMessage.run_id == question.run_id),
        )
        return (
            await session.scalar(
                select(Run.id).where(
                    Run.id == question.run_id,
                    Run.owner_id == principal.id,
                    Run.resource_type == 'chat',
                    Run.resource_id == conversation_id,
                    Run.status.in_(('failed', 'cancelled', 'interrupted')),
                    ~replies.exists(),
                )
            )
            is not None
        )

    async def add_regenerated_reply(
        self,
        session: AsyncSession,
        *,
        conversation_id: UUID,
        run_id: UUID,
        target: RegenerationTarget,
        skill_snapshots: Sequence[SkillSnapshot],
        request_context: ChatRequestContext | None = None,
    ) -> None:
        session.add(
            ChatMessage(
                conversation_id=conversation_id,
                run_id=run_id,
                role='assistant',
                content='',
                reply_to_message_id=target.question.id,
                generation_index=target.next_generation_index,
                skill_snapshots=[value.model_dump(mode='json') for value in skill_snapshots],
                request_context=request_context.model_dump(mode='json') if request_context else {},
            )
        )

    @staticmethod
    def _conversation(row: Conversation) -> ConversationInfo:
        return ConversationInfo(
            id=row.id,
            title=row.title,
            created_at=row.created_at,
            last_activity_at=row.created_at,
            version=row.version,
            archived=row.archived,
        )

    @staticmethod
    def context_message(row: ChatMessage) -> ModelMessage:
        inputs = [PreparedAttachment.model_validate(value) for value in row.attachment_inputs]
        extra = ''.join(
            f'\n\n[Attachment: {item.summary.original_filename}]\n{item.text}'
            for item in inputs
            if item.image_data is None
        )
        images = tuple(ModelImage(item.image_data) for item in inputs if item.image_data is not None)
        return ModelMessage(cast("Literal['user', 'assistant']", row.role), row.content + extra, images)

    async def edit_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: UUID,
        *,
        expected_version: int,
        title: str | None = None,
        archived: bool | None = None,
        remove: bool = False,
    ) -> ConversationInfo:
        await self.require_conversation(session, principal, conversation_id, lock=True)
        row = await session.get(Conversation, conversation_id)
        assert row is not None
        if row.version != expected_version:
            raise AppError('conversation_version_conflict', '对话已变化，请刷新', 409)
        if title is not None:
            row.title = title
        if archived is not None:
            row.archived = archived
        if remove:
            row.deleted_at = utcnow()
        row.version += 1
        await session.flush()
        return self._conversation(row)

    async def reference_run_ids(
        self, session: AsyncSession, principal: Principal, conversation_id: UUID
    ) -> tuple[UUID, ...]:
        await self.require_conversation(session, principal, conversation_id)
        return tuple(
            await session.scalars(
                select(ChatMessage.run_id).where(ChatMessage.conversation_id == conversation_id).distinct()
            )
        )
