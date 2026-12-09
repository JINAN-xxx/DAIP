"""Parsing configuration and durable task facts; network IO belongs to the application."""

from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, exists, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from daip.modules.knowledge.contracts import JOB_TERMINAL
from daip.modules.knowledge.orm import KnowledgeBase, KnowledgeDocument, KnowledgeJob
from daip.modules.knowledge.parsing_contracts import PARSE_TERMINAL, ParsingClaim
from daip.modules.knowledge.parsing_orm import ParsingJob
from daip.shared.errors import AppError
from daip.shared.time import utcnow


class ParsingStore:
    async def require_parent(self, session: AsyncSession, parent_id: UUID, owner_id: UUID, file_id: UUID) -> None:
        found = await session.scalar(
            select(KnowledgeJob.id)
            .join(KnowledgeBase, KnowledgeBase.id == KnowledgeJob.base_id)
            .join(
                KnowledgeDocument,
                and_(KnowledgeDocument.base_id == KnowledgeBase.id, KnowledgeDocument.file_id == file_id),
            )
            .where(
                KnowledgeJob.id == parent_id,
                KnowledgeJob.status.not_in((*JOB_TERMINAL, 'cancel_requested')),
                KnowledgeBase.owner_id == owner_id,
                KnowledgeBase.deleted_at.is_(None),
                KnowledgeBase.active_job_id == parent_id,
                KnowledgeDocument.deleted_at.is_(None),
                KnowledgeDocument.job_id == parent_id,
            )
        )
        if found is None:
            raise AppError('knowledge_cancelled', '解析任务已失效', 409)

    async def ensure(
        self,
        session: AsyncSession,
        *,
        parent_id: UUID,
        owner_id: UUID,
        file_id: UUID,
        sha256: str,
        version: int,
        acl_version: int,
        config: dict[str, object],
    ) -> tuple[str, UUID | None, str | None, str | None]:
        await self.require_parent(session, parent_id, owner_id, file_id)
        await session.execute(
            insert(ParsingJob)
            .values(
                id=uuid4(),
                parent_id=parent_id,
                owner_id=owner_id,
                file_id=file_id,
                source_sha256=sha256,
                source_version=version,
                source_acl_version=acl_version,
                config=config,
                engine='local',
                phase='selecting',
                history=[],
                deadline=utcnow() + timedelta(seconds=int(str(config['timeout_seconds']))),
                next_poll_at=utcnow(),
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            .on_conflict_do_nothing(index_elements=['parent_id', 'file_id', 'source_sha256'])
        )
        row = await session.scalar(
            select(ParsingJob).where(
                ParsingJob.parent_id == parent_id, ParsingJob.file_id == file_id, ParsingJob.source_sha256 == sha256
            )
        )
        assert row is not None
        return row.phase, row.artifact_id, row.error_code, row.error_message

    async def claim(self, session: AsyncSession) -> ParsingClaim | None:
        row = await session.scalar(
            select(ParsingJob)
            .where(
                ParsingJob.phase.not_in(PARSE_TERMINAL),
                ParsingJob.next_poll_at <= utcnow(),
                or_(ParsingJob.lease_until.is_(None), ParsingJob.lease_until <= utcnow()),
            )
            .order_by(ParsingJob.next_poll_at, ParsingJob.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if row is None:
            return None
        if row.phase == 'creating' and row.task_id is None:
            row.phase, row.error_code = 'submission_unknown', 'parse_submission_unknown'
            row.error_message = '解析提交结果待确认，原文件已保留，请联系管理员核对原任务'
            row.token, row.lease_until = None, None
            return None
        row.token, row.lease_until = uuid4(), utcnow() + timedelta(seconds=60)
        return ParsingClaim(
            row.id,
            row.parent_id,
            row.owner_id,
            row.file_id,
            row.source_sha256,
            row.source_version,
            row.source_acl_version,
            dict(row.config),
            row.engine,
            row.phase,
            row.task_id,
            row.upstream_file_id,
            row.artifact_id,
            row.token,
            row.created_at,
            row.deadline,
            row.engine_version,
            row.parser_version,
        )

    async def owned(self, session: AsyncSession, claim: ParsingClaim) -> ParsingJob:
        row = await session.get(ParsingJob, claim.id, with_for_update=True, populate_existing=True)
        if row is None or row.token != claim.token or row.lease_until is None or row.lease_until <= utcnow():
            raise AppError('parse_lease_lost', '解析执行权已失效', 409)
        return row

    async def update(  # noqa: PLR0913 - persist a fenced parse result and its resumable upload target together
        self,
        session: AsyncSession,
        claim: ParsingClaim,
        *,
        phase: str,
        delay: float = 0,
        task_id: str | None = None,
        upstream_file_id: str | None = None,
        engine_version: str | None = None,
        parser_version: str | None = None,
        artifact_id: UUID | None = None,
        upload_target: dict[str, object] | None = None,
        error: AppError | None = None,
    ) -> None:
        row = await self.owned(session, claim)
        row.phase, row.next_poll_at, row.updated_at = phase, utcnow() + timedelta(seconds=delay), utcnow()
        if task_id is not None:
            row.task_id = task_id
        if upstream_file_id is not None:
            row.upstream_file_id = upstream_file_id
        if engine_version is not None:
            row.engine_version = engine_version
        if parser_version is not None:
            row.parser_version = parser_version
        if artifact_id is not None:
            row.artifact_id = artifact_id
        if upload_target is not None:
            row.config = {**row.config, 'upload_target': upload_target}
        if phase in PARSE_TERMINAL:
            row.config = {key: value for key, value in row.config.items() if key != 'upload_target'}
        if error is not None:
            row.error_code, row.error_message = error.code[:64], error.message[:300]
        row.token, row.lease_until = None, None

    async def creating(self, session: AsyncSession, claim: ParsingClaim) -> None:
        row = await self.owned(session, claim)
        row.phase = 'creating'

    async def fallback(self, session: AsyncSession, claim: ParsingClaim, code: str) -> None:
        row = await self.owned(session, claim)
        if row.engine not in {'local', 'cloud'}:
            raise AppError('invalid_parse_fallback', '基础解析没有后续解析服务', 409)
        now = utcnow()
        attempt = {'engine': row.engine, 'reason': code[:64], 'finished_at': now.isoformat()}
        if row.task_id is not None:
            attempt['task_id'] = row.task_id
        row.history = [*row.history, attempt]
        row.config = {key: value for key, value in row.config.items() if key != 'upload_target'}
        row.engine = 'cloud' if row.engine == 'local' else 'native'
        row.phase, row.task_id, row.upstream_file_id = 'selecting', None, None
        row.engine_version, row.parser_version = None, None
        row.error_code, row.error_message = None, None
        # Each parser gets its own finite budget. An exhausted local deadline
        # must not immediately expire cloud/native without attempting them.
        row.deadline = now + timedelta(seconds=int(str(row.config['timeout_seconds'])))
        row.next_poll_at, row.updated_at = now, now
        row.token, row.lease_until = None, None

    async def local_slot(self, session: AsyncSession, claim: ParsingClaim) -> bool:
        await session.execute(text('SELECT pg_advisory_xact_lock(784247012)'))
        return not bool(
            await session.scalar(
                select(
                    exists().where(
                        ParsingJob.id != claim.id,
                        ParsingJob.engine == 'local',
                        ParsingJob.phase.in_(('creating', 'uploading', 'polling', 'downloading')),
                    )
                )
            )
        )

    async def active(self, session: AsyncSession) -> bool:
        return bool(await session.scalar(select(exists().where(ParsingJob.phase.not_in(PARSE_TERMINAL)))))
