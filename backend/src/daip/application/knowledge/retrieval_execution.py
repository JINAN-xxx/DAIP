"""Recall, Embedding and reranking stages for durable knowledge preparation."""

from typing import TYPE_CHECKING, Protocol
from uuid import UUID, uuid5

from daip.application.execution.admission import AdmissionIdentity
from daip.application.knowledge.graph.retrieval import GraphRetrieval
from daip.modules.billing.public import lock_billing_admission
from daip.modules.knowledge.public import (
    FINAL_HITS,
    MAX_FINAL_HITS,
    PER_BASE_CANDIDATES,
    GraphQueryRequest,
    Hit,
    RetrievalBase,
    RetrievalState,
    VectorPort,
    balance_candidates,
    fingerprint,
    rank_candidates,
    validate_vectors,
)
from daip.modules.models.public import ModelBinding, ModelMessage, ModelRequest
from daip.runtime.contracts import TERMINAL_STATUSES
from daip.shared.errors import AppError
from daip.shared.time import utcnow

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from daip.application.execution.admission import RunAdmission
    from daip.infrastructure.database import Database
    from daip.modules.knowledge.public import BuildStore, RetrievalStore
    from daip.runtime.runs import RunStore
    from daip.shared.principal import Principal

MAX_HITS_BYTES = 24000
RERANK_SCORE_FLOOR = 0.5


class RetrievalAccessCheck(Protocol):
    async def __call__(
        self, session: 'AsyncSession', state: 'RetrievalState', *, lock: bool = False
    ) -> 'Principal': ...


def final_hit_limit(state: RetrievalState) -> int:
    return min(MAX_FINAL_HITS, int(state.request.get('top_k', FINAL_HITS)))


def rerank_binding(state: RetrievalState) -> ModelBinding | None:
    value = state.dependencies.get('rerank_binding')
    return ModelBinding.model_validate(value) if value is not None else None


def rerank_batches(state: RetrievalState, candidates: list[Hit]) -> list[list[Hit]]:
    # UTF-8 bytes are a conservative estimate. Bound each paid step rather than
    # dropping sources or reserving the entire multilingual corpus at once.
    query_size = len(str(state.request['query']).encode()) + 16
    budget = int(
        dict(state.dependencies.get('retrieval_diagnostics', {})).get(
            'rerank_batch_budget', sum(len(hit.content.encode()) + 16 for hit in candidates) + query_size
        )
    )
    batches: list[list[Hit]] = [[]]
    size = query_size
    for hit in candidates:
        cost = len(hit.content.encode()) + 16
        if batches[-1] and size + cost > budget:
            batches.append([])
            size = query_size
        batches[-1].append(hit)
        size += cost
    return batches


class RetrievalExecution:
    def __init__(
        self,
        database: 'Database',
        store: 'RetrievalStore',
        steps: 'BuildStore',
        runs: 'RunStore',
        admission: 'RunAdmission',
        *,
        rerank_batch_tokens: int,
        check_access: RetrievalAccessCheck,
    ) -> None:
        self.database = database
        self.store = store
        self.steps = steps
        self.runs = runs
        self.admission = admission
        self.rerank_batch_tokens = rerank_batch_tokens
        self.check_access = check_access
        self.graph: GraphRetrieval | None = None
        self.graph_degrade_seconds = 40.0
        self.graph_post_degrade_seconds = 20.0

    def attach_graph(self, graph: GraphRetrieval) -> None:
        self.graph = graph

    async def advance(self, state: RetrievalState, token: UUID, vectors_backend: VectorPort) -> bool:
        """Advance retrieval, returning true once the bounded result has been persisted."""
        bases = self.store.bases(state)
        async with self.database.sessions.begin() as session:
            principal = await self.check_access(session, state)
            await self.store.revalidate(session, principal, bases)
            await self.store.owned(session, state.id, token)

        mixed_bases = [base for base in bases if base.retrieval_mode == 'mixed' and base.sources]
        graph_only_bases = [base for base in bases if base.retrieval_mode == 'graph' and base.sources]
        vector_bases = [base for base in bases if base.retrieval_mode in {'vector', 'mixed'} and base.sources]
        graph_bases = mixed_bases + graph_only_bases

        # ---- Graph channel: submit jobs and poll (multi-tick) ----
        if graph_bases and state.dependencies.get('retrieval_graph_candidates') is None:
            jobs = state.dependencies.get('retrieval_graph_jobs')
            if jobs is None:
                submitted = await self._submit_graph(state, token, graph_bases, principal, 'hybrid')
                if not submitted:
                    state.dependencies['retrieval_graph_jobs'] = {}
                    mixed_bases = []
                    graph_only_bases = []
                    graph_bases = []
                else:
                    jobs = state.dependencies.get('retrieval_graph_jobs') or {}
            if jobs:
                outcome, graph_hits = await self._collect_graph(state, token, graph_bases, principal, jobs)
                if outcome == 'degraded':
                    state.dependencies['retrieval_graph_jobs'] = {}
                    mixed_bases = []
                    graph_only_bases = []
                    graph_bases = []
                elif outcome == 'ready':
                    state.dependencies['retrieval_graph_candidates'] = [
                        hit.model_dump(mode='json') for hit in graph_hits
                    ]
                    async with self.database.sessions.begin() as session:
                        await self.store.freeze_graph_candidates(session, state.id, token, graph_hits)

        # ---- Vector channel: embed, recall, freeze (multi-tick) ----
        frozen = state.dependencies.get('retrieval_candidates')
        if vector_bases and frozen is None:
            vectors = await self._embedding_vectors(state, token, vector_bases)
            if vectors is None:
                return False
            hits = await self._recall(state, vector_bases, vectors, vectors_backend)
            diagnostics: dict[str, object] = {
                'candidate_count': len(hits),
                'rerank_batch_budget': self.rerank_batch_tokens,
                'retrieval_channel': 'vector',
                'retrieval_modes': {
                    str(base.base_id): 'hybrid' if base.spec.hybrid else 'vector' for base in vector_bases
                },
                'rerank_status': 'no_candidates' if not hits else 'pending',
            }
            async with self.database.sessions.begin() as session:
                principal = await self.check_access(session, state, lock=True)
                await self.store.revalidate(session, principal, vector_bases, hits=hits, lock=True)
                await self.store.freeze_candidates(session, state.id, token, hits, diagnostics)
            state.dependencies.update(
                retrieval_candidates=[hit.model_dump(mode='json') for hit in hits],
                retrieval_diagnostics=diagnostics,
            )
            frozen = state.dependencies['retrieval_candidates']

        # ---- Still waiting on the graph channel? Degrade to vector-only once the wait budget expires ----
        if graph_bases and state.dependencies.get('retrieval_graph_candidates') is None:
            started = state.dependencies.get('retrieval_graph_started_at')
            if started is None:
                started = utcnow().timestamp()
                state.dependencies['retrieval_graph_started_at'] = started
            elapsed = utcnow().timestamp() - float(started)
            remaining = (state.deadline - utcnow()).total_seconds()
            budget = min(self.graph_degrade_seconds, remaining - self.graph_post_degrade_seconds)
            if elapsed >= budget:
                async with self.database.sessions.begin() as session:
                    principal = await self.check_access(session, state, lock=True)
                    await self.store.revalidate(session, principal, bases, lock=True)
                    await self.store.freeze_graph_candidates(session, state.id, token, [])
                    await self.store.freeze_graph_jobs(session, state.id, token, {})
                state.dependencies['retrieval_graph_jobs'] = {}
                state.dependencies['retrieval_graph_candidates'] = []
                diagnostics = dict(state.dependencies.get('retrieval_diagnostics', {}))
                diagnostics['retrieval_channel'] = 'vector_degraded'
                diagnostics['graph_degraded'] = True
                diagnostics['graph_wait_seconds'] = round(elapsed, 2)
                state.dependencies['retrieval_diagnostics'] = diagnostics
            else:
                return False

        # ---- Merge vector + graph candidates, then rerank and complete ----
        vector_hits = [Hit.model_validate(hit) for hit in (frozen or [])]
        graph_hits = [
            Hit.model_validate(hit) for hit in (state.dependencies.get('retrieval_graph_candidates') or [])
        ]
        merged = self._merge_candidates(vector_hits, graph_hits)
        ranked = await self._rerank(state, token, bases, merged)
        if ranked is None:
            return False
        if graph_hits:
            channel = 'mixed' if vector_hits else 'graph'
            diagnostics = dict(state.dependencies.get('retrieval_diagnostics', {}))
            diagnostics['retrieval_channel'] = channel
        else:
            diagnostics = None
        await self._complete(state, token, bases, ranked, diagnostics)
        return True

    @staticmethod
    def _merge_candidates(vector_hits: list[Hit], graph_hits: list[Hit]) -> list[Hit]:
        """Union vector and graph hits, deduplicating by (knowledge_base_id, chunk_id) then by (file_id, content_hash)."""
        merged: list[Hit] = []
        seen_chunk: set[tuple[UUID, UUID]] = set()
        seen_source: set[tuple[UUID, str]] = set()
        for hit in [*vector_hits, *graph_hits]:
            if (hit.knowledge_base_id, hit.chunk_id) in seen_chunk:
                continue
            seen_chunk.add((hit.knowledge_base_id, hit.chunk_id))
            if hit.content_hash is not None:
                source_key = (hit.file_id, hit.content_hash)
                if source_key in seen_source:
                    continue
                seen_source.add(source_key)
            merged.append(hit)
        return merged

    async def _submit_graph(
        self,
        state: RetrievalState,
        token: UUID,
        bases: list[RetrievalBase],
        principal: 'Principal',
        graph_mode: str | None = None,
    ) -> dict[str, str] | None:
        graph = self.graph
        if graph is None:
            return None
        jobs: dict[str, str] = {}
        targets = [base for base in bases if base.sources]
        base_ids = [base.base_id for base in targets]
        try:
            if targets and await graph.available() and await graph.ready(principal, base_ids):
                for base in targets:
                    body = GraphQueryRequest(
                        client_request_id=uuid5(state.id, 'graph_query:' + str(base.base_id)),
                        query=str(state.request['query']),
                        mode=graph_mode or self._graph_mode(state),
                        top_k=min(8, final_hit_limit(state)),
                    )
                    info = await graph.submit(principal, base.base_id, body)
                    if info is None:
                        await graph.cancel(principal, jobs)
                        jobs = {}
                        break
                    jobs[str(base.base_id)] = str(info.id)
            async with self.database.sessions.begin() as session:
                principal = await self.check_access(session, state, lock=True)
                await self.store.revalidate(session, principal, bases, lock=True)
                await self.store.freeze_graph_jobs(session, state.id, token, jobs)
        except Exception:
            await graph.cancel(principal, jobs)
            raise
        state.dependencies['retrieval_graph_jobs'] = jobs
        return jobs or None

    async def _collect_graph(
        self,
        state: RetrievalState,
        token: UUID,
        bases: list[RetrievalBase],
        principal: 'Principal',
        jobs: dict[str, str],
    ) -> tuple[str, list[Hit]]:
        graph = self.graph
        if graph is None:
            return 'degraded', []
        groups: list[list[Hit]] = []
        pending = degraded = False
        for base in bases:
            job_id = jobs.get(str(base.base_id))
            if job_id is None:
                continue
            try:
                info = await graph.status(principal, base.base_id, UUID(job_id))
                result = graph.result(info)
            except AppError:
                degraded = True
                break
            if result is None:
                pending = True
                continue
            try:
                async with self.database.sessions() as session:
                    groups.append(await self.store.graph_provenance(session, base, result.sources))
            except AppError:
                degraded = True
                break
        if degraded:
            await graph.cancel(principal, jobs)
            async with self.database.sessions.begin() as session:
                principal = await self.check_access(session, state, lock=True)
                await self.store.revalidate(session, principal, bases, hits=[], lock=True)
                await self.store.freeze_graph_jobs(session, state.id, token, {})
            state.dependencies['retrieval_graph_jobs'] = {}
            return 'degraded', []
        if pending:
            diagnostics = dict(state.dependencies.get('retrieval_diagnostics', {}))
            modes = dict(diagnostics.get('retrieval_modes', {}))
            for base in bases:
                modes.setdefault(str(base.base_id), base.retrieval_mode)
            diagnostics.update(
                candidate_count=sum(len(group) for group in groups),
                retrieval_channel='graph',
                rerank_batch_budget=self.rerank_batch_tokens,
                rerank_status='pending',
                retrieval_modes=modes,
            )
            async with self.database.sessions.begin() as session:
                principal = await self.check_access(session, state, lock=True)
                await self.store.revalidate(session, principal, bases, lock=True)
                await self.store.diagnostics(session, state.id, token, diagnostics)
                await self.store.release(session, state.id, token, 'searching')
            state.dependencies['retrieval_diagnostics'] = diagnostics
            return 'pending', []
        return 'ready', balance_candidates(groups)

    async def _complete(
        self,
        state: RetrievalState,
        token: UUID,
        bases: list[RetrievalBase],
        ranked: list[Hit],
        diagnostics: dict[str, object] | None = None,
    ) -> bool:
        limit = final_hit_limit(state)
        bounded: list[Hit] = []
        size = 0
        seen_bases: set[UUID] = set()
        for hit in ranked:
            if hit.knowledge_base_id in seen_bases:
                continue
            cost = len(hit.model_dump_json().encode())
            if size + cost > MAX_HITS_BYTES:
                continue
            bounded.append(hit)
            seen_bases.add(hit.knowledge_base_id)
            size += cost
            if len(bounded) >= limit:
                break
        if len(bounded) < limit:
            chosen: set[UUID] = {hit.chunk_id for hit in bounded}
            for hit in ranked:
                if hit.chunk_id in chosen:
                    continue
                cost = len(hit.model_dump_json().encode())
                if size + cost > MAX_HITS_BYTES:
                    continue
                bounded.append(hit)
                chosen.add(hit.chunk_id)
                size += cost
                if len(bounded) >= limit:
                    break
        order = {hit.chunk_id: index for index, hit in enumerate(ranked)}
        bounded.sort(key=lambda hit: order[hit.chunk_id])
        async with self.database.sessions.begin() as session:
            principal = await self.check_access(session, state, lock=True)
            await self.store.revalidate(session, principal, bases, hits=bounded, lock=True)
            if diagnostics is not None:
                merged_diagnostics = {
                    **dict(state.dependencies.get('retrieval_diagnostics', {})),
                    **dict(diagnostics),
                }
                await self.store.diagnostics(session, state.id, token, merged_diagnostics)
            await self.store.freeze_graph_jobs(session, state.id, token, {})
            await self.store.completed(session, state.id, token, bounded)
        return True

    @staticmethod
    def _graph_mode(state: RetrievalState) -> str:
        """图谱通道固定使用 hybrid：仅实体与关系两路，不含 naive 分块支。"""
        mode = state.request.get('graph_mode')
        return mode if mode in {'mix', 'local', 'global', 'hybrid', 'naive'} else 'hybrid'

    async def _recall(
        self,
        state: RetrievalState,
        bases: list[RetrievalBase],
        vectors: dict[str, list[float]],
        vectors_backend: VectorPort,
    ) -> list[Hit]:
        groups = []
        for base in bases:
            if not base.sources:
                continue
            arguments = (base.spec, vectors[base.spec.fingerprint])
            documents = [source.document_id for source in base.sources]
            timeout = max(0.01, (state.deadline - utcnow()).total_seconds())
            if base.spec.hybrid:
                rows = await vectors_backend.hybrid_search(
                    *arguments,
                    str(state.request['query']),
                    PER_BASE_CANDIDATES,
                    documents,
                    timeout_seconds=timeout,
                )
            else:
                rows = await vectors_backend.search(
                    *arguments,
                    PER_BASE_CANDIDATES,
                    documents,
                    timeout_seconds=timeout,
                )
            async with self.database.sessions() as session:
                candidates = await self.store.provenance(session, base, rows)
            # COSINE thresholds apply only to the legacy dense channel.
            if base.spec.retrieval_version == 1:
                candidates = [
                    hit for hit in candidates if hit.score >= float(state.request.get('similarity_threshold', 0))
                ]
            groups.append(candidates[:PER_BASE_CANDIDATES])
        return balance_candidates(groups)

    async def _rerank(
        self, state: RetrievalState, token: UUID, bases: list[RetrievalBase], candidates: list[Hit]
    ) -> list[Hit] | None:
        if not candidates:
            return []
        diagnostics = dict(state.dependencies.get('retrieval_diagnostics', {}))
        batches = rerank_batches(state, candidates)
        ranked: list[Hit] = []
        for index, batch in enumerate(batches):
            key = 'query_rerank' if index == 0 else f'query_rerank:{index}'
            result = await self._rerank_batch(state, token, bases, batch, key)
            if result is None:
                return None
            ranked.extend(result)
        order = {hit.chunk_id: index for index, hit in enumerate(candidates)}
        ranked.sort(key=lambda hit: (-(hit.rerank_score or 0), order[hit.chunk_id]))
        floor = float(state.request.get('rerank_score_floor', RERANK_SCORE_FLOOR))
        kept = [hit for hit in ranked if (hit.rerank_score or 0) >= floor]
        if not kept and ranked:
            best_rerank = max((hit.rerank_score or 0) for hit in ranked)
            best_fusion = max((hit.score or 0) for hit in ranked)
            if best_rerank < floor and best_fusion >= floor:
                ranked.sort(key=lambda hit: (-(hit.score or 0), order[hit.chunk_id]))
                kept = [hit for hit in ranked if (hit.score or 0) >= floor]
                diagnostics['rerank_degraded'] = True
                diagnostics['rerank_best_score'] = round(best_rerank, 6)
        limit = final_hit_limit(state)
        effective = {hit.knowledge_base_id for hit in kept}
        selected: list[Hit] = []
        if effective and limit > 0:
            quota = max(1, min(2, limit // len(effective)))
            chosen: set[UUID] = set()
            counts: dict[UUID, int] = {}
            for hit in kept:
                if counts.get(hit.knowledge_base_id, 0) >= quota:
                    continue
                selected.append(hit)
                chosen.add(hit.chunk_id)
                counts[hit.knowledge_base_id] = counts.get(hit.knowledge_base_id, 0) + 1
            for hit in kept:
                if len(selected) >= limit:
                    break
                if hit.chunk_id in chosen:
                    continue
                selected.append(hit)
                chosen.add(hit.chunk_id)
        per_base = {
            str(base_id): {
                'recalled': sum(1 for hit in candidates if hit.knowledge_base_id == base_id),
                'passed_floor': sum(1 for hit in kept if hit.knowledge_base_id == base_id),
                'selected': sum(1 for hit in selected if hit.knowledge_base_id == base_id),
            }
            for base_id in {hit.knowledge_base_id for hit in ranked}
        }
        async with self.database.sessions.begin() as session:
            ids = [
                await self.steps.step(session, state.id, 'query_rerank' if index == 0 else f'query_rerank:{index}')
                for index in range(len(batches))
            ]
            await self.store.diagnostics(
                session,
                state.id,
                token,
                {
                    **diagnostics,
                    'rerank_status': 'completed',
                    'rerank_batch_count': len(batches),
                    'rerank_run_ids': [str(value) for value in ids],
                    'rerank_run_id': str(ids[0]),
                    'rerank_score_floor': floor,
                    'rerank_kept_count': len(kept),
                    'rerank_dropped_count': len(ranked) - len(kept),
                    'per_base': per_base,
                },
            )
        state.dependencies['retrieval_diagnostics'] = {
            **diagnostics,
            'rerank_status': 'completed',
            'rerank_score_floor': floor,
            'rerank_kept_count': len(kept),
            'per_base': per_base,
        }
        return selected

    async def _rerank_batch(
        self,
        state: RetrievalState,
        token: UUID,
        bases: list[RetrievalBase],
        candidates: list[Hit],
        step_key: str = 'query_rerank',
    ) -> list[Hit] | None:
        binding = rerank_binding(state)
        if binding is None:
            raise AppError('knowledge_rerank_required', '检索缺少重排模型，请重新发起检索', 409)
        if not candidates:
            return []
        async with self.database.sessions.begin() as session:
            child_id = await self.steps.step(session, state.id, step_key)
        if child_id is None:
            async with self.database.sessions.begin() as session:
                await lock_billing_admission(session)
                principal = await self.check_access(session, state, lock=True)
                await self.store.revalidate(session, principal, bases, hits=candidates, lock=True)
                await self.store.owned(session, state.id, token)
                request = ModelRequest(
                    binding=binding.model_copy(
                        update={
                            'options': binding.options.model_copy(
                                update={
                                    'top_n': max(final_hit_limit(state), len(candidates)),
                                    'return_documents': False,
                                }
                            )
                        }
                    ),
                    messages=(
                        ModelMessage('user', str(state.request['query'])),
                        *(ModelMessage('user', hit.content) for hit in candidates),
                    ),
                    execution_deadline=state.deadline,
                    execution_timeout_seconds=max(
                        0.1,
                        min(
                            float(str(state.dependencies.get('rerank_timeout_seconds', 5))),
                            (state.deadline - utcnow()).total_seconds() - 0.3,
                        ),
                    ),
                )
                value = fingerprint(request.model_dump(mode='json'))
                request_id = uuid5(state.id, step_key)
                await self.runs.lock_request(session, state.owner_id, request_id)
                run = await self.runs.existing_request(session, state.owner_id, request_id, value)
                if run is None:
                    run = await self.admission.reserve(
                        session,
                        identity=AdmissionIdentity(
                            owner_id=state.owner_id, billing_owner_id=state.owner_id, key_id=state.key_id
                        ),
                        resource_type='knowledge_rerank',
                        resource_id=state.id,
                        client_request_id=request_id,
                        fingerprint=value,
                        request=request,
                        usage_source='knowledge_retrieval',
                    )
                await self.steps.add_step(session, state.id, step_key, run.id, value)
                await self.store.diagnostics(
                    session,
                    state.id,
                    token,
                    {**dict(state.dependencies.get('retrieval_diagnostics', {})), 'rerank_status': 'pending'},
                )
                await self.store.release(session, state.id, token, 'waiting_models')
            return None
        async with self.database.sessions() as session:
            run = await self.runs.resource_snapshot(session, child_id, 'knowledge_rerank', state.id)
        if run.status not in TERMINAL_STATUSES:
            async with self.database.sessions.begin() as session:
                await self.store.diagnostics(
                    session,
                    state.id,
                    token,
                    {**dict(state.dependencies.get('retrieval_diagnostics', {})), 'rerank_status': 'pending'},
                )
                await self.store.release(session, state.id, token, 'waiting_models')
            return None
        diagnostics = dict(state.dependencies.get('retrieval_diagnostics', {}))
        diagnostics.update(
            rerank_run_id=str(run.id),
            rerank_milliseconds=max(0, int((utcnow() - run.created_at).total_seconds() * 1000)),
        )
        if run.status == 'completed':
            ranked = rank_candidates(candidates, run.result)
            diagnostics['rerank_status'] = 'completed'
        else:
            ranked = []
            diagnostics.update(rerank_status='failed', rerank_reason=run.error.code if run.error else run.status)
        # Revalidate access before publishing either a result or failure diagnostics.
        async with self.database.sessions.begin() as session:
            principal = await self.check_access(session, state, lock=True)
            await self.store.revalidate(session, principal, bases, hits=candidates, lock=True)
            await self.store.diagnostics(session, state.id, token, diagnostics)
        if run.status != 'completed':
            raise AppError('knowledge_rerank_failed', '重排执行失败或结果不确定，本次未返回检索结果', 502)
        return ranked

    async def _embedding_vectors(
        self, state: RetrievalState, token: UUID, bases: list[RetrievalBase]
    ) -> dict[str, list[float]] | None:
        grouped = {base.spec.fingerprint: base for base in bases if base.sources}
        vectors = {}
        for binding_key, base in grouped.items():
            step_key = 'query_embedding:' + binding_key
            async with self.database.sessions.begin() as session:
                child_id = await self.steps.step(session, state.id, step_key)
            if child_id is None:
                async with self.database.sessions.begin() as session:
                    await lock_billing_admission(session)
                    owner = await self.check_access(session, state, lock=True)
                    await self.store.revalidate(session, owner, bases)
                    await self.store.owned(session, state.id, token)
                    request = ModelRequest(
                        binding=base.binding,
                        messages=(ModelMessage('user', str(state.request['query'])),),
                        execution_deadline=state.deadline,
                        execution_timeout_seconds=max(
                            0.1,
                            min(
                                float(str(state.dependencies.get('embedding_timeout_seconds', 10))),
                                (state.deadline - utcnow()).total_seconds(),
                            ),
                        ),
                    )
                    value = fingerprint(request.model_dump(mode='json'))
                    request_id = uuid5(state.id, step_key)
                    await self.runs.lock_request(session, state.owner_id, request_id)
                    run = await self.runs.existing_request(session, state.owner_id, request_id, value)
                    if run is None:
                        run = await self.admission.reserve(
                            session,
                            identity=AdmissionIdentity(
                                owner_id=state.owner_id, billing_owner_id=state.owner_id, key_id=state.key_id
                            ),
                            resource_type='knowledge_embedding',
                            resource_id=state.id,
                            client_request_id=request_id,
                            fingerprint=value,
                            request=request,
                            usage_source='knowledge_retrieval',
                        )
                    await self.steps.add_step(session, state.id, step_key, run.id, value)
                    await self.store.release(session, state.id, token, 'waiting_models')
                return None
            async with self.database.sessions() as session:
                run = await self.runs.resource_snapshot(session, child_id, 'knowledge_embedding', state.id)
            if run.status not in TERMINAL_STATUSES:
                async with self.database.sessions.begin() as session:
                    await self.store.release(session, state.id, token, 'waiting_models')
                return None
            if run.status != 'completed':
                raise AppError(
                    'knowledge_embedding_failed',
                    '知识库向量模型调用失败，本次检索已停止。请稍后重试；若持续失败，请检查 Embedding 模型连接。',
                    502,
                )
            vectors[binding_key] = validate_vectors(run.result, 1, base.spec.dimension)[0]
        return vectors