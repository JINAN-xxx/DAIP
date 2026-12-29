"""Graph admission and full-source authorization owned by the knowledge domain."""

from datetime import timedelta
from math import ceil
from typing import Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import delete, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from daip.modules.knowledge.graph.contracts import (
    GRAPH_TERMINAL,
    GraphBuildRequest,
    GraphChunk,
    GraphConfig,
    GraphConfigInfo,
    GraphConfigPatch,
    GraphDocumentSource,
    GraphFrozen,
    GraphJobInfo,
    GraphOperation,
    GraphPreviewRequest,
    GraphPreviewResult,
    GraphProgress,
    GraphQueryRequest,
    GraphQueryResult,
    GraphStatus,
    sdk_chunk_id,
)
from daip.modules.knowledge.graph.orm import GraphAttempt, GraphConfiguration, GraphGeneration, GraphJob, GraphPin
from daip.modules.knowledge.orm import IndexGeneration, KnowledgeBase, KnowledgeChunk, KnowledgeDocument
from daip.modules.knowledge.service import KnowledgeService
from daip.modules.knowledge.values import binding_fingerprint, fingerprint
from daip.modules.models.public import ModelBinding
from daip.runtime.contracts import RunError
from daip.shared.errors import AppError
from daip.shared.platform_permissions import require_capability
from daip.shared.principal import Principal
from daip.shared.time import utcnow

GRAPH_BUILD_MAX_SECONDS = 2 * 60 * 60
GRAPH_INDEXING_ALLOWANCE_SECONDS = 300


class GraphService:
    def __init__(self, knowledge: KnowledgeService) -> None:
        self.knowledge = knowledge

    async def config(
        self, session: AsyncSession, principal: Principal, base_id: UUID, *, available: bool
    ) -> GraphConfigInfo:
        base = await self.knowledge.require(session, principal, base_id)
        row = await session.get(GraphConfiguration, base_id)
        stale = False
        if row is not None and row.active_revision is not None:
            try:
                owner = await self.knowledge.identity.principal_for_user(session, base.owner_id)
                await self._active_generation(session, owner, base_id)
            except AppError:
                stale = True
        strategies: tuple[Literal['auto', 'default', 'low'], ...] = ('auto', 'default')
        if row is not None:
            try:
                binding = await self.knowledge.models.bindings.resolve(session, row.llm_model_id, lock=False)
            except AppError:
                pass
            else:
                if await self.knowledge.models.bindings.supports_low_reasoning(session, binding):
                    strategies = ('auto', 'default', 'low')
        return GraphConfigInfo(
            config=GraphConfig.model_validate(row, from_attributes=True) if row else None,
            available=available,
            active_revision=row.active_revision if row else None,
            requires_rebuild=stale or bool(row and not row.active_revision),
            can_manage=await self.knowledge.can_maintain(session, principal, base),
            supported_reasoning_strategies=strategies,
        )

    async def patch(self, session: AsyncSession, principal: Principal, base_id: UUID, body: GraphConfigPatch) -> None:
        await self.knowledge.require(session, principal, base_id, manage=True)
        binding = await self.knowledge.models.bindings.resolve(session, body.llm_model_id)
        await self.knowledge.require(session, principal, base_id, manage=True, lock=True)
        if binding.model_type != 'chat':
            raise AppError('graph_chat_required', '图谱抽取需要聊天模型', 422)
        await self._require_reasoning_strategy(session, binding, body.reasoning_strategy)
        row = await session.scalar(
            select(GraphConfiguration)
            .where(GraphConfiguration.base_id == base_id)
            .execution_options(populate_existing=True)
        )
        actual = row.version if row else 0
        if body.expected_version != actual:
            raise AppError('graph_version_conflict', '图谱配置已更新，请刷新后重试', 409)
        fields = body.model_dump(exclude={'expected_version'})
        if row is None:
            session.add(GraphConfiguration(base_id=base_id, version=1, **fields))
        else:
            for name, value in fields.items():
                setattr(row, name, value)
            row.version += 1
            row.updated_at = utcnow()

    async def _require_reasoning_strategy(self, session: AsyncSession, binding: ModelBinding, strategy: str) -> None:
        if strategy == 'disabled' or (
            strategy == 'low' and not await self.knowledge.models.bindings.supports_low_reasoning(session, binding)
        ):
            raise AppError('unsupported_capability', '当前模型连接不支持所选图谱推理策略', 422)

    async def _freeze_source(
        self, session: AsyncSession, principal: Principal, owner: Principal, base_id: UUID, document: KnowledgeDocument
    ) -> GraphDocumentSource:
        if document.deleted_at is not None or document.active_revision is None or document.base_id != base_id:
            raise AppError('graph_source_stale', '图谱来源已变化', 409)
        for actor in (owner,) if owner.id == principal.id else (owner, principal):
            source = await self.knowledge.materials.document_source_snapshot(session, actor, document, lock=True)
        if source.sha256 != document.source_sha256:
            raise AppError('graph_source_stale', '图谱来源已变化', 409)
        if document.artifact_file_id is None:
            raise AppError('graph_source_unparsed', '图谱需要已解析的受管来源', 409)
        original = await self.knowledge.files.require(session, owner, document.file_id, active=True, lock=True)
        artifact = await self.knowledge.files.require(session, owner, document.artifact_file_id, active=True, lock=True)
        if not artifact.parser_version or artifact.source_file_id != document.file_id:
            raise AppError('graph_source_unparsed', '图谱来源解析身份不完整', 409)
        return GraphDocumentSource(
            document_id=document.id,
            document_version=document.version,
            document_revision=document.active_revision,
            file_owner_id=original.owner_id,
            artifact_version=artifact.version,
            artifact_acl_version=artifact.acl_version,
            artifact_sha256=artifact.sha256,
            parser_version=artifact.parser_version,
            **source.model_dump(),
        )

    async def lock_models(self, session: AsyncSession, frozen: GraphFrozen, rerank: ModelBinding | None = None) -> None:
        """Lock the original model set; stopped-writer proof needs no live model."""
        await self.knowledge.models.bindings.lock_many(
            session,
            sorted(
                {
                    frozen.config.llm_model_id,
                    UUID(str(frozen.embedding_binding['model_id'])),
                    *([rerank.model_id] if rerank is not None else []),
                }
            ),
        )

    async def _lock_dependencies(
        self, session: AsyncSession, principal: Principal, base_id: UUID, expected: GraphFrozen | None
    ) -> tuple[KnowledgeBase, GraphConfig, dict[UUID, ModelBinding]]:
        base = await self.knowledge.require(session, principal, base_id)
        config_row = await session.scalar(
            select(GraphConfiguration)
            .where(GraphConfiguration.base_id == base_id)
            .execution_options(populate_existing=True)
        )
        if config_row is None or base.active_revision is None:
            raise AppError('graph_not_configured', '请先配置图谱并完成向量索引', 409)
        config = GraphConfig.model_validate(config_row, from_attributes=True)
        embedding_id = base.embed_model_id
        if expected is not None and (
            config != expected.config or embedding_id != UUID(str(expected.embedding_binding['model_id']))
        ):
            raise AppError('graph_stale', '图谱来源、模型或配置已变化，请重新构建', 409)
        model_ids = sorted({config.llm_model_id, embedding_id})
        await self.knowledge.models.bindings.lock_many(session, model_ids)
        base = await self.knowledge.require(session, principal, base_id, lock=True)
        config_row = await session.scalar(
            select(GraphConfiguration)
            .where(GraphConfiguration.base_id == base_id)
            .execution_options(populate_existing=True)
        )
        if (
            config_row is None
            or GraphConfig.model_validate(config_row, from_attributes=True) != config
            or base.embed_model_id != embedding_id
        ):
            raise AppError('graph_stale', '图谱来源、模型或配置已变化，请重新构建', 409)
        # These rows and their connections are already locked. Never extend the
        # model set while owning the base, including after a concurrent rebind.
        bindings = await self.knowledge.models.bindings.resolve_many(session, model_ids)
        return base, config, bindings

    async def freeze(
        self, session: AsyncSession, principal: Principal, base_id: UUID, *, expected: GraphFrozen | None = None
    ) -> GraphFrozen:
        base, config, bindings = await self._lock_dependencies(session, principal, base_id, expected)
        owner = await self.knowledge.identity.principal_for_user(session, base.owner_id)
        llm, embedding = bindings[config.llm_model_id], bindings[base.embed_model_id]
        if llm.model_type != 'chat' or embedding.model_type != 'embedding':
            raise AppError('unsupported_graph_models', '图谱需要聊天和Embedding模型的明确绑定', 422)
        await self._require_reasoning_strategy(session, llm, config.reasoning_strategy)
        generation = await session.get(IndexGeneration, base.active_revision)
        if generation is None or generation.status != 'active' or generation.base_id != base.id:
            raise AppError('graph_source_stale', '知识索引不可用，请重新构建', 409)
        if generation.fingerprint != binding_fingerprint(embedding):
            raise AppError('graph_source_stale', '知识索引模型已变化，请重新构建', 409)
        chunks = list(
            await session.scalars(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.generation_id == base.active_revision)
                .order_by(KnowledgeChunk.document_id, KnowledgeChunk.ordinal)
            )
        )
        if not chunks:
            raise AppError('graph_empty', '没有可用于图谱的受管分块', 409)
        documents = {
            row.id: row
            for row in await session.scalars(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.id.in_({c.document_id for c in chunks}))
                .order_by(KnowledgeDocument.file_id, KnowledgeDocument.id)
            )
        }
        sources = [
            await self._freeze_source(session, principal, owner, base.id, document) for document in documents.values()
        ]
        if any(
            c.document_revision != documents[c.document_id].active_revision
            or c.file_id != documents[c.document_id].file_id
            for c in chunks
        ):
            raise AppError('graph_source_stale', '图谱分块版本与来源不匹配', 409)
        try:
            values = [
                GraphChunk(
                    id=c.id,
                    document_id=c.document_id,
                    file_id=c.file_id,
                    index_revision=c.generation_id,
                    document_revision=c.document_revision,
                    ordinal=c.ordinal,
                    content=c.content,
                    content_hash=c.content_hash,
                    sdk_id=sdk_chunk_id(c.document_id, c.id),
                )
                for c in chunks
            ]
        except ValueError:
            raise AppError('graph_source_invalid', '受管分块身份或内容指纹无效', 503) from None
        if generation.dimension is None:
            raise AppError('graph_source_stale', '知识索引维度不可用', 409)
        snapshot = GraphFrozen(
            base_id=base.id,
            base_owner_id=base.owner_id,
            config=config,
            llm_binding=llm.model_dump(mode='json'),
            embedding_binding=embedding.model_dump(mode='json'),
            index_revision=base.active_revision,
            dimension=generation.dimension,
            base_version=base.version,
            base_acl_version=base.acl_version,
            sources=sources,
            chunks=values,
            content_fingerprint='0' * 64,
            fingerprint='0' * 64,
        )
        snapshot = snapshot.model_copy(update={'content_fingerprint': self._content_fingerprint(snapshot)})
        return snapshot.model_copy(
            update={'fingerprint': fingerprint(snapshot.model_dump(mode='json', exclude={'fingerprint'}))}
        )

    @staticmethod
    def _content_fingerprint(frozen: GraphFrozen) -> str:
        payload = frozen.model_dump(
            mode='json', exclude={'fingerprint', 'content_fingerprint', 'base_version', 'base_acl_version'}
        )
        payload['sources'] = [
            source.model_dump(
                mode='json',
                include={
                    'document_id',
                    'document_revision',
                    'file_id',
                    'sha256',
                    'artifact_file_id',
                    'artifact_sha256',
                    'parser_version',
                },
            )
            for source in frozen.sources
        ]
        return fingerprint(payload)

    @staticmethod
    def validate_frozen(frozen: GraphFrozen) -> None:
        payload = frozen.model_dump(mode='json', exclude={'fingerprint'})
        if (
            fingerprint(payload) != frozen.fingerprint
            or GraphService._content_fingerprint(frozen) != frozen.content_fingerprint
        ):
            raise AppError('graph_snapshot_corrupt', '图谱快照指纹不匹配', 503)

    @staticmethod
    def _validate_generation(generation: GraphGeneration) -> None:
        frozen = GraphFrozen.model_validate(generation.frozen)
        GraphService.validate_frozen(frozen)
        expected = {
            'base_id': str(generation.base_id),
            'revision': str(generation.id),
            'attempt_id': str(generation.attempt_id),
            'fingerprint': frozen.fingerprint,
            'dimension': frozen.dimension,
            'workspace': 'g_' + generation.attempt_id.hex,
        }
        if generation.fingerprint != frozen.fingerprint or generation.manifest != expected:
            raise AppError('graph_manifest_invalid', '图谱版本完整身份不匹配', 503)

    async def authorize(self, session: AsyncSession, principal: Principal, base_id: UUID, frozen: GraphFrozen) -> None:
        self.validate_frozen(frozen)
        current = await self.freeze(session, principal, base_id, expected=frozen)
        if current.content_fingerprint != frozen.content_fingerprint:
            raise AppError('graph_stale', '图谱来源、模型或配置已变化，请重新构建', 409)

    async def _active_generation(self, session: AsyncSession, principal: Principal, base_id: UUID) -> GraphGeneration:
        await self.knowledge.require(session, principal, base_id)
        config = await session.get(GraphConfiguration, base_id)
        generation = (
            await session.get(GraphGeneration, config.active_revision) if config and config.active_revision else None
        )
        if generation is None or generation.status != 'active':
            raise AppError('graph_not_ready', '图谱尚未完成构建', 409)
        self._validate_generation(generation)
        await self.authorize(session, principal, base_id, GraphFrozen.model_validate(generation.frozen))
        config = await session.scalar(
            select(GraphConfiguration)
            .where(GraphConfiguration.base_id == base_id)
            .execution_options(populate_existing=True)
        )
        current_generation: GraphGeneration | None = await session.scalar(
            select(GraphGeneration).where(GraphGeneration.id == generation.id).execution_options(populate_existing=True)
        )
        if (
            config is None
            or current_generation is None
            or config.active_revision != current_generation.id
            or current_generation.status != 'active'
        ):
            raise AppError('graph_stale', '图谱活动版本已变化，请重新读取', 409)
        return current_generation

    async def ready(self, session: AsyncSession, principal: Principal, base_id: UUID) -> bool:
        await self.knowledge.require(session, principal, base_id)
        config = await session.get(GraphConfiguration, base_id)
        generation = (
            await session.get(GraphGeneration, config.active_revision) if config and config.active_revision else None
        )
        return generation is not None and generation.status == 'active'

    async def replay(
        self,
        session: AsyncSession,
        principal: Principal,
        base_id: UUID,
        body: GraphBuildRequest | GraphPreviewRequest | GraphQueryRequest,
        operation: GraphOperation,
    ) -> GraphJobInfo | None:
        await self.knowledge.require(session, principal, base_id)
        digest = fingerprint({'base_id': base_id, 'operation': operation, 'request': body.model_dump(mode='json')})
        row = await session.scalar(
            select(GraphJob).where(
                GraphJob.actor_id == principal.id, GraphJob.client_request_id == body.client_request_id
            )
        )
        if row is None:
            return None
        if row.base_id != base_id or row.request_fingerprint != digest:
            raise AppError('idempotency_conflict', '请求标识已用于其他内容', 409)
        return await self.job(session, principal, base_id, row.id)

    async def reuse_active(
        self,
        session: AsyncSession,
        principal: Principal,
        base_id: UUID,
        owner_id: UUID,
        body: GraphBuildRequest,
        frozen: GraphFrozen,
        digest: str,
    ) -> GraphJobInfo | None:
        if body.rebuild:
            return None
        config = await session.get(GraphConfiguration, base_id)
        generation = (
            await session.get(GraphGeneration, config.active_revision) if config and config.active_revision else None
        )
        if generation is None or generation.status != 'active':
            return None
        previous_frozen = GraphFrozen.model_validate(generation.frozen)
        if previous_frozen.content_fingerprint != frozen.content_fingerprint:
            return None
        self._validate_generation(generation)
        previous = await session.scalar(
            select(GraphJob)
            .where(
                GraphJob.graph_revision == generation.id, GraphJob.operation == 'build', GraphJob.status == 'completed'
            )
            .order_by(GraphJob.created_at.desc())
            .limit(1)
        )
        if previous is None or previous.result is None:
            return None
        result = GraphPreviewResult.model_validate(previous.result).model_copy(update={'seconds': 0.0})
        job_id, attempt_id = uuid4(), uuid4()
        now = utcnow()
        job = GraphJob(
            id=job_id,
            base_id=base_id,
            actor_id=principal.id,
            owner_id=owner_id,
            client_request_id=body.client_request_id,
            request_fingerprint=digest,
            operation='build',
            status='completed',
            phase='reused',
            attempt_id=attempt_id,
            graph_revision=generation.id,
            frozen=frozen.model_dump(mode='json'),
            request=body.model_dump(mode='json'),
            total_documents=len(frozen.sources),
            processed_documents=len(frozen.sources),
            progress=GraphProgress(
                extracted_chunks=result.chunks,
                total_chunks=result.chunks,
                entities=result.entities,
                relations=result.relations,
            ).model_dump(),
            result=result.model_dump(),
            created_at=now,
            updated_at=now,
            finished_at=now,
        )
        session.add(job)
        await session.flush()
        session.add(
            GraphAttempt(
                id=attempt_id,
                job_id=job_id,
                status='completed',
                workspace='g_' + attempt_id.hex,
                deadline=now,
                writer_stopped=True,
                stopped_at=now,
            )
        )
        await session.flush()
        return self._info(job)

    @staticmethod
    def _job_timeout_seconds(config: GraphConfig, total_chunks: int | None) -> int:
        if total_chunks is None:
            return config.timeout_seconds
        # LightRAG can extract and glean once per chunk; leave time for vector writes.
        rounds = ceil(total_chunks / config.concurrency)
        return min(GRAPH_BUILD_MAX_SECONDS, 2 * rounds * config.timeout_seconds + GRAPH_INDEXING_ALLOWANCE_SECONDS)

    @staticmethod
    def _selection_counts(
        body: GraphBuildRequest | GraphPreviewRequest | GraphQueryRequest,
        frozen: GraphFrozen,
        operation: GraphOperation,
    ) -> tuple[int | None, int | None]:
        selected = list(frozen.chunks)
        if isinstance(body, GraphPreviewRequest):
            if body.document_id is not None:
                selected = [chunk for chunk in selected if chunk.document_id == body.document_id]
            selected = selected[:3]
            if not selected:
                raise AppError('graph_preview_empty', '没有可用于试构建的受管分块', 404)
        total_documents = len({chunk.document_id for chunk in selected}) if operation != 'query' else None
        total_chunks = len(selected) if operation != 'query' else None
        return total_documents, total_chunks

    async def _request(
        self,
        session: AsyncSession,
        body: GraphBuildRequest | GraphPreviewRequest | GraphQueryRequest,
        operation: GraphOperation,
        base_id: UUID,
    ) -> dict[str, object]:
        request = body.model_dump(mode='json')
        if operation == 'query':
            binding = await self.knowledge.retrieval_rerank_binding(session, [base_id])
            request['_rerank_binding'] = binding.model_dump(mode='json')
        return request

    async def admit(
        self,
        session: AsyncSession,
        principal: Principal,
        base_id: UUID,
        body: GraphBuildRequest | GraphPreviewRequest | GraphQueryRequest,
        operation: GraphOperation,
    ) -> GraphJobInfo:
        base = await self.knowledge.require(session, principal, base_id, manage=operation in {'build', 'preview'})
        if operation in {'build', 'preview'}:
            self.knowledge.idle(base)
        key = int(fingerprint({'actor': principal.id, 'request': body.client_request_id, 'kind': 'graph'})[:16], 16) - (
            1 << 63
        )
        await session.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': key})
        digest = fingerprint({'base_id': base_id, 'operation': operation, 'request': body.model_dump(mode='json')})
        existing = await session.scalar(
            select(GraphJob).where(
                GraphJob.actor_id == principal.id, GraphJob.client_request_id == body.client_request_id
            )
        )
        if existing is not None:
            if existing.request_fingerprint != digest or existing.base_id != base_id:
                raise AppError('idempotency_conflict', '请求标识已用于其他内容', 409)
            return await self.job(session, principal, base_id, existing.id)
        frozen = await self.freeze(session, principal, base_id)
        base = await self.knowledge.require(
            session, principal, base_id, manage=operation in {'build', 'preview'}, lock=True
        )
        if operation in {'build', 'preview'}:
            self.knowledge.idle(base)
        revision = uuid4()
        if isinstance(body, GraphQueryRequest):
            generation = await self._active_generation(session, principal, base_id)
            revision = generation.id
        else:
            if frozen.config.version != body.expected_version:
                raise AppError('graph_version_conflict', '图谱配置已更新', 409)
            if await session.scalar(
                select(GraphJob.id)
                .where(
                    GraphJob.base_id == base_id,
                    GraphJob.operation.in_(('build', 'preview')),
                    GraphJob.status.not_in(GRAPH_TERMINAL),
                )
                .limit(1)
            ):
                raise AppError('graph_busy', '图谱仍有执行中的任务', 409)
        if isinstance(body, GraphBuildRequest):
            reused = await self.reuse_active(session, principal, base_id, base.owner_id, body, frozen, digest)
            if reused is not None:
                return reused
        total_documents, total_chunks = self._selection_counts(body, frozen, operation)
        job_timeout = self._job_timeout_seconds(frozen.config, total_chunks)
        request = await self._request(session, body, operation, base_id)
        attempt_id, job_id = uuid4(), uuid4()
        job = GraphJob(
            id=job_id,
            base_id=base_id,
            actor_id=principal.id,
            owner_id=principal.id if operation == 'query' else base.owner_id,
            client_request_id=body.client_request_id,
            request_fingerprint=digest,
            operation=operation,
            attempt_id=attempt_id,
            graph_revision=revision,
            frozen=frozen.model_dump(mode='json'),
            request=request,
            total_documents=total_documents,
            processed_documents=0 if operation != 'query' else None,
            progress=GraphProgress(total_chunks=total_chunks).model_dump(),
        )
        session.add(job)
        await session.flush()
        session.add(
            GraphAttempt(
                id=attempt_id,
                job_id=job_id,
                workspace='g_' + attempt_id.hex,
                deadline=utcnow() + timedelta(seconds=job_timeout),
            )
        )
        await session.flush()
        if operation == 'query':
            session.add(
                GraphPin(
                    generation_id=revision,
                    job_id=job_id,
                    owner_token=attempt_id,
                    lease_until=utcnow() + timedelta(seconds=frozen.config.timeout_seconds + 10),
                )
            )
        if operation != 'query':
            session.add(
                GraphGeneration(
                    id=revision,
                    base_id=base_id,
                    attempt_id=attempt_id,
                    fingerprint=frozen.fingerprint,
                    manifest={},
                    frozen=frozen.model_dump(mode='json'),
                )
            )
        await session.flush()
        return self._info(job)

    async def authorize_history(
        self, session: AsyncSession, principal: Principal, base_id: UUID, frozen: GraphFrozen
    ) -> None:
        self.validate_frozen(frozen)
        await self.knowledge.require(session, principal, base_id)
        if frozen.base_id != base_id:
            raise AppError('graph_snapshot_corrupt', '图谱作业归属不匹配', 503)
        owner = await self.knowledge.identity.principal_for_user(session, frozen.base_owner_id)
        for source in frozen.sources:
            for actor in (owner,) if owner.id == principal.id else (owner, principal):
                current = await self.knowledge.files.source_snapshot(
                    session, actor, source.file_id, lock=True, artifact_file_id=source.artifact_file_id
                )
                if current.sha256 != source.sha256:
                    raise AppError('graph_source_changed', '历史图谱来源内容已变化', 409)
            artifact = await self.knowledge.files.require(session, principal, source.artifact_file_id, active=True)
            if artifact.sha256 != source.artifact_sha256 or artifact.parser_version != source.parser_version:
                raise AppError('graph_source_changed', '历史图谱解析来源已变化', 409)

    async def query_status(
        self, session: AsyncSession, principal: Principal, base_id: UUID, job_id: UUID
    ) -> GraphJobInfo:
        """Poll a query job cheaply; retrieval revalidates provenance against its own frozen snapshot."""
        await self.knowledge.require(session, principal, base_id)
        row = await session.get(GraphJob, job_id)
        if row is None or row.base_id != base_id or row.operation != 'query' or row.actor_id != principal.id:
            raise AppError('graph_job_not_found', '图谱作业不存在', 404)
        return self._info(row)

    async def job(self, session: AsyncSession, principal: Principal, base_id: UUID, job_id: UUID) -> GraphJobInfo:
        base = await self.knowledge.require(session, principal, base_id)
        row = await session.get(GraphJob, job_id)
        if row is None or row.base_id != base_id or (row.operation == 'query' and row.actor_id != principal.id):
            raise AppError('graph_job_not_found', '图谱作业不存在', 404)
        await self.authorize_history(session, principal, base_id, GraphFrozen.model_validate(row.frozen))
        info = self._info(row)
        if isinstance(info.result, GraphQueryResult) and not self.knowledge.manages(principal, base):
            info = info.model_copy(update={'result': info.result.model_copy(update={'diagnostics': {}})})
        return info

    async def jobs(self, session: AsyncSession, principal: Principal, base_id: UUID) -> list[GraphJobInfo]:
        base = await self.knowledge.require(session, principal, base_id)
        rows = list(
            await session.scalars(
                select(GraphJob)
                .where(
                    GraphJob.base_id == base_id, or_(GraphJob.operation != 'query', GraphJob.actor_id == principal.id)
                )
                .order_by(GraphJob.created_at.desc())
                .limit(50)
            )
        )
        result = []
        for row in rows:
            try:
                await self.authorize_history(session, principal, base_id, GraphFrozen.model_validate(row.frozen))
            except AppError as error:
                if error.status_code in {403, 404, 409}:
                    continue
                raise
            info = self._info(row)
            if isinstance(info.result, GraphQueryResult) and not self.knowledge.manages(principal, base):
                info = info.model_copy(update={'result': info.result.model_copy(update={'diagnostics': {}})})
            result.append(info)
        return result

    async def cancel(self, session: AsyncSession, principal: Principal, base_id: UUID, job_id: UUID) -> GraphJobInfo:
        # Match worker renewal: base -> job -> attempt -> current source ACL.
        # History cancellation also permits queued/terminal attempts, so it
        # deliberately does not use the worker's running lease/token guard.
        await self.knowledge.require(session, principal, base_id, lock=True)
        row = await session.scalar(
            select(GraphJob)
            .where(
                GraphJob.id == job_id,
                GraphJob.base_id == base_id,
                or_(GraphJob.operation != 'query', GraphJob.actor_id == principal.id),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise AppError('graph_job_not_found', '图谱作业不存在', 404)
        require_capability(principal, 'knowledge', 'query' if row.operation == 'query' else 'rebuild')
        attempt = await session.scalar(
            select(GraphAttempt)
            .where(GraphAttempt.id == row.attempt_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        await self.authorize_history(session, principal, base_id, GraphFrozen.model_validate(row.frozen))
        if row.actor_id != principal.id:
            await self.knowledge.require(session, principal, base_id, manage=True)
        if row.status == 'pending' and attempt is not None and attempt.owner_token is None:
            attempt.status = 'cancelled'
            attempt.writer_stopped = True
            attempt.stopped_at = utcnow()
            row.status = 'cancelled'
            row.phase = 'finished'
            row.finished_at = utcnow()
            row.updated_at = utcnow()
            row.version += 1
            row.error = {'code': 'graph_cancelled', 'message': '图谱作业已取消'}
            row.cancel_requested_at = utcnow()
            if row.operation != 'query' and row.graph_revision is not None:
                generation = await session.get(GraphGeneration, row.graph_revision)
                if generation is not None:
                    generation.status = 'retired'
                    generation.gc_after = utcnow()
            await session.execute(delete(GraphPin).where(GraphPin.job_id == row.id))
        if row.status not in GRAPH_TERMINAL:
            row.cancel_requested_at = row.cancel_requested_at or utcnow()
            row.status = 'draining'
            row.version += 1
            row.updated_at = utcnow()
        return self._info(row)

    @staticmethod
    def _info(row: GraphJob) -> GraphJobInfo:
        result = None
        if row.result is not None:
            result = (
                GraphQueryResult.model_validate(row.result)
                if row.operation == 'query'
                else GraphPreviewResult.model_validate(row.result)
            )
        return GraphJobInfo(
            id=row.id,
            base_id=row.base_id,
            operation=cast('GraphOperation', row.operation),
            status=cast('GraphStatus', row.status),
            phase=row.phase,
            version=row.version,
            attempt_id=row.attempt_id,
            graph_revision=row.graph_revision,
            processed_documents=row.processed_documents,
            total_documents=row.total_documents,
            progress=GraphProgress.model_validate(row.progress),
            error=RunError.model_validate(row.error) if row.error else None,
            result=result,
            cancel_allowed=row.status not in GRAPH_TERMINAL,
            created_at=row.created_at,
            updated_at=row.updated_at,
            finished_at=row.finished_at,
        )
