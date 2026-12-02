import asyncio
import json
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from tests.core.integration.test_knowledge import VectorFixture, embedding_model
from tests.core.legacy_work import legacy_work_request
from tests.core.permission_support import member_knowledge_permissions  # noqa: F401 - pytest fixture by name
from tests.core.provider import ProviderServer
from zhiheng.modules.developer.orm import KeyMinuteBucket
from zhiheng.modules.knowledge.orm import KnowledgeBase, RetrievalIntent
from zhiheng.runtime.orm import Run
from zhiheng.shared.time import utcnow
from zhiheng.worker.execution import execute_run


async def source(admin: httpx.AsyncClient, name: str, content: bytes) -> dict[str, Any]:
    response = await admin.post(
        '/api/files', params={'filename': name}, content=content, headers={'content-type': 'application/octet-stream'}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def finish_job(admin: httpx.AsyncClient, app: FastAPI, job: dict[str, Any]) -> dict[str, Any]:
    container = app.state.container
    for _ in range(40):
        await container.knowledge_jobs.tick(UUID(job['id']))
        async with container.database.sessions() as session:
            pending = list(await session.scalars(select(Run.id).where(Run.status == 'pending')))
        for run_id in pending:
            await execute_run(container, run_id)
        job = (await admin.get(f'/api/knowledge/jobs/{job["id"]}')).json()
        if job['status'] in {'completed', 'partial', 'failed', 'cancelled', 'interrupted'}:
            return job
    raise AssertionError(str(job))


async def ready_base(
    admin: httpx.AsyncClient, app: FastAPI, provider: ProviderServer, *, legacy: bool = False
) -> dict[str, Any]:
    container = app.state.container
    container.knowledge_jobs.vectors = container.knowledge_preparation.vectors = VectorFixture()
    model = await embedding_model(admin, provider)
    base = (await admin.post('/api/knowledge/bases', json={'name': 'Managed', 'embed_model_id': model})).json()
    if legacy:
        # These fixtures represent databases created before independent library materials.
        async with container.database.sessions.begin() as session:
            row = await session.get(KnowledgeBase, UUID(base['id']))
            assert row is not None
            row.document_policy = 'legacy'
    file = await source(admin, 'guide.txt', b'The service listens on port 8080.')
    job = await finish_job(
        admin,
        app,
        (
            await admin.post(
                f'/api/knowledge/bases/{base["id"]}/documents',
                json={
                    'file_ids': [file['id']],
                    'client_request_id': str(uuid4()),
                },
            )
        ).json(),
    )
    assert job['status'] == 'completed', str(job)
    return base


async def test_failed_import_preserves_pointer_and_partial_carries_vectors(
    admin: httpx.AsyncClient,
    app: FastAPI,
    provider: ProviderServer,
) -> None:
    container = app.state.container
    vectors = VectorFixture()
    container.knowledge_jobs.vectors = vectors
    model = await embedding_model(admin, provider)
    base = (await admin.post('/api/knowledge/bases', json={'name': 'Recovery', 'embed_model_id': model})).json()
    initial = await source(admin, 'old.txt', b'Old active knowledge.')
    bad = await source(admin, 'broken.pdf', b'%PDF-1.7\ntruncated document')
    endpoint = f'/api/knowledge/bases/{base["id"]}/documents'
    job = await finish_job(
        admin,
        app,
        (
            await admin.post(
                endpoint,
                json={
                    'file_ids': [initial['id']],
                    'client_request_id': str(uuid4()),
                },
            )
        ).json(),
    )
    assert job['status'] == 'completed'
    active = job['index_revision']
    failed = await finish_job(
        admin,
        app,
        (
            await admin.post(
                endpoint,
                json={
                    'file_ids': [bad['id']],
                    'client_request_id': str(uuid4()),
                },
            )
        ).json(),
    )
    assert failed['status'] == 'failed'
    assert failed['document_results'][0]['error']['code'] == 'invalid_document'
    assert (await admin.get(f'/api/knowledge/bases/{base["id"]}')).json()['active_revision'] == active
    good = await source(admin, 'new.txt', b'New knowledge.')
    # Reimports deduplicate existing library documents, including the failed source above.
    partial_bad = await source(admin, 'partial-broken.pdf', b'%PDF-1.7\ntruncated document')
    partial = await finish_job(
        admin,
        app,
        (
            await admin.post(
                endpoint,
                json={
                    'file_ids': [good['id'], partial_bad['id']],
                    'client_request_id': str(uuid4()),
                },
            )
        ).json(),
    )
    assert partial['status'] == 'partial', str(partial)
    assert len(vectors.rows[UUID(partial['index_revision'])]) == 2
    assert len(provider.requests) == 2


async def assert_public_preparation_metering(app: FastAPI, intent_id: UUID, key_id: UUID) -> None:
    from zhiheng.modules.billing.orm import Invocation

    async with app.state.container.database.sessions() as session:
        stored = await session.get(RetrievalIntent, intent_id)
        assert stored is not None and stored.hits
        billed = await session.execute(
            select(Invocation.operation, Invocation.source).where(Invocation.key_id == key_id)
        )
        assert set(billed.all()) == {
            ('chat', 'agent_invocation'),
            ('embedding', 'knowledge_retrieval'),
            ('rerank', 'knowledge_retrieval'),
        }
        assert await session.scalar(select(KeyMinuteBucket.requests).where(KeyMinuteBucket.key_id == key_id)) == 1


@pytest.mark.parametrize('stream', [False, True], ids=['json', 'sse'])
async def test_public_preparation_key_scope_polling_replay_and_cancel(
    admin: httpx.AsyncClient,
    app: FastAPI,
    provider: ProviderServer,
    model_id: str,
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
) -> None:
    from tests.core.integration.test_agents import issue_agent_key
    from tests.core.integration.test_knowledge import finish_preparation
    from tests.core.legacy_work import published

    base = await ready_base(admin, app, provider)
    for model in (model_id, base['embed_model_id']):
        response = await admin.post(
            f'/api/models/{model}/rate-cards',
            json={
                'billing_mode': 'token',
                'input_price': '0.000001',
                'output_price': '0.000001',
            },
        )
        assert response.status_code == 201, response.text
    agent = await published(admin, model_id, knowledge_base_ids=[base['id']])
    clock = utcnow()
    monkeypatch.setattr('zhiheng.modules.developer.limits.utcnow', lambda: clock)
    key = await issue_agent_key(admin, agent, rpm_limit=1, concurrency_limit=1)
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    body = {
        'user': 'test-user',
        'message': 'Which port?',
        'client_request_id': str(uuid4()),
        'stream': stream,
    }
    endpoint = f'/v1/agents/{agent["id"]}/chat/completions'
    with monkeypatch.context() as immediate:
        immediate.setattr('zhiheng.api.inference.agents.PREPARATION_WAIT_SECONDS', 0)
        timed_out = await admin.post(endpoint, headers=headers, json=body)
    assert timed_out.status_code == 504, timed_out.text
    assert timed_out.json()['error']['code'] == 'knowledge_preparation_wait_timeout'
    response = await admin.post(endpoint, headers={**headers, 'Prefer': 'respond-async'}, json=body)
    assert response.status_code == 202, response.text
    intent = response.json()
    fields = {'kind', 'id', 'status', 'phase', 'polling_url', 'run', 'error'}
    assert set(intent) == fields | {'conversation_id'}
    assert intent['polling_url'] == f'/v1/agents/{agent["id"]}/preparations/{intent["id"]}'
    assert response.headers['Location'] == intent['polling_url']
    assert response.headers['Cache-Control'] == 'no-store'
    assert key['model_ids'] == []
    retry = await admin.post(endpoint, headers={**headers, 'Prefer': 'respond-async'}, json=body)
    assert retry.status_code == 202 and retry.json()['id'] == intent['id']
    assert retry.headers['Preference-Applied'] == 'respond-async'
    limited = await admin.post(
        endpoint, headers=headers, json={**body, 'user': 'another-user', 'client_request_id': str(uuid4())}
    )
    assert limited.status_code == 429 and limited.headers['Retry-After'].isdigit(), limited.text
    other = await issue_agent_key(admin, agent)
    assert (
        await admin.get(intent['polling_url'], headers={'Authorization': 'Bearer ' + other['api_key']})
    ).status_code == 404
    changed = await admin.post(endpoint, headers=headers, json={**body, 'stream': not stream})
    assert changed.status_code == 409 and changed.json()['error']['code'] == 'idempotency_conflict'
    assert (await admin.get(f'/api/knowledge/preparations/{intent["id"]}')).status_code == 404
    intent = await finish_preparation(admin, app, intent, headers)
    assert set(intent) == fields
    assert set(intent['run']) == {'id', 'status', 'text', 'error'}
    assert intent['run']['status'] == 'completed' and intent['run']['text'] == '你好'
    await assert_public_preparation_metering(app, UUID(intent['id']), UUID(key['id']))
    count = len(provider.requests)
    await admin.patch(f'/api/models/{base["embed_model_id"]}', json={'enabled': False})
    replay = await admin.post(endpoint, headers=headers, json=body)
    assert replay.status_code == 200, replay.text
    assert len(provider.requests) == count
    cancelled = await legacy_work_request(admin, 'POST', intent['polling_url'] + '/cancel', headers=headers, json={})
    assert cancelled.status_code == 200 and cancelled.json() == intent
    assert cancelled.headers['Cache-Control'] == 'no-store'


async def test_public_round_can_cancel_knowledge_preparation(
    admin: httpx.AsyncClient, app: FastAPI, provider: ProviderServer, model_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.core.integration.test_agents import issue_agent_key
    from tests.core.legacy_work import published

    base = await ready_base(admin, app, provider)
    agent = await published(admin, model_id, knowledge_base_ids=[base['id']])
    key = await issue_agent_key(admin, agent)
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    request_id = str(uuid4())
    user = {'user': 'test-user'}
    body = {
        **user,
        'message': 'Which port?',
        'client_request_id': request_id,
        'stream': True,
        'stream_options': {'include_progress': True},
    }
    prefix = f'/v1/agents/{agent["id"]}'
    accepted = await admin.post(prefix + '/chat/completions', headers={**headers, 'Prefer': 'respond-async'}, json=body)
    assert accepted.status_code == 202, accepted.text
    lookup = prefix + f'/requests/{request_id}'
    pending = await admin.get(lookup, headers=headers, params=user)
    assert pending.status_code == 200, pending.text
    assert pending.json()['phase'] == 'knowledge_preparation' and pending.json()['status'] == 'queued'
    assert pending.json()['run'] is None
    with monkeypatch.context() as immediate:
        immediate.setattr('zhiheng.api.inference.agents.PREPARATION_WAIT_SECONDS', 0)
        expired = await admin.post(prefix + '/chat/completions', headers=headers, json=body)
    assert expired.status_code == 200 and expired.text.startswith('event: progress\n'), expired.text
    assert '"code":"knowledge_preparation_wait_timeout"' in expired.text
    assert (await admin.get(lookup, headers=headers, params=user)).json() == pending.json()
    assert (await admin.post(lookup + '/cancel', headers=headers, json={'user': 'other'})).status_code == 404
    stopped = await admin.post(lookup + '/cancel', headers=headers, json=user)
    assert stopped.status_code == 200 and stopped.json()['status'] == 'cancelled', stopped.text
    assert stopped.json()['run'] is None
    assert (await admin.get(lookup, headers=headers, params=user)).json() == stopped.json()
    replay = await admin.post(prefix + '/chat/completions', headers=headers, json=body)
    assert replay.status_code == 200 and '"code":"knowledge_cancelled"' in replay.text, replay.text
    assert '[DONE]' not in replay.text


async def test_public_agent_knowledge_concurrency_preserves_retry_hint(
    admin: httpx.AsyncClient, app: FastAPI, provider: ProviderServer, model_id: str
) -> None:
    from tests.core.integration.test_agents import issue_agent_key
    from tests.core.legacy_work import published

    base = await ready_base(admin, app, provider)
    agent = await published(admin, model_id, knowledge_base_ids=[base['id']])
    key = await issue_agent_key(admin, agent, concurrency_limit=1)
    auth = {'Authorization': 'Bearer ' + key['api_key']}
    endpoint = f'/v1/agents/{agent["id"]}/chat/completions'
    first = {'user': 'first', 'message': 'Which port?', 'client_request_id': str(uuid4())}
    second = {**first, 'user': 'second', 'client_request_id': str(uuid4())}
    preparation = app.state.container.knowledge_preparation

    queued = await admin.post(endpoint, headers={**auth, 'Prefer': 'respond-async'}, json=first)
    assert queued.status_code == 202, queued.text
    first_intent = UUID(queued.json()['id'])
    await preparation.tick(first_intent)
    waiting = await admin.get(queued.json()['polling_url'], headers=auth)
    assert waiting.json()['status'] == 'waiting_models', waiting.text

    async with asyncio.TaskGroup() as group:
        pending = group.create_task(admin.post(endpoint, headers=auth, json=second))
        async with asyncio.timeout(10):
            while True:
                async with app.state.container.database.sessions() as session:
                    intent_id = await session.scalar(
                        select(RetrievalIntent.id).where(
                            RetrievalIntent.key_id == UUID(key['id']), RetrievalIntent.id != first_intent
                        )
                    )
                if intent_id is not None:
                    break
                await asyncio.sleep(0.02)
        await preparation.tick(intent_id)
        limited = await asyncio.wait_for(pending, 10)

    assert limited.status_code == 429 and limited.json()['error']['code'] == 'rate_limit_exceeded', limited.text
    assert limited.headers['Retry-After'] == '1'
    state = await admin.get(f'/v1/agents/{agent["id"]}/preparations/{intent_id}', headers=auth)
    assert state.status_code == 200 and state.json()['status'] == 'failed', state.text
    assert 'retry_after' not in state.json() and 'retry_after' not in state.json()['error']


@pytest.mark.parametrize('stream', [False, True], ids=['json', 'sse'])
@pytest.mark.parametrize('progress', [False, True])
async def test_public_agent_returns_answer_in_first_request(  # noqa: PLR0915 - verify first response and idempotent replay
    admin: httpx.AsyncClient,
    app: FastAPI,
    provider: ProviderServer,
    model_id: str,
    stream: bool,
    progress: bool,
) -> None:
    from tests.core.integration.test_agents import issue_agent_key
    from tests.core.integration.test_knowledge import finish_preparation
    from tests.core.legacy_work import published

    base = await ready_base(admin, app, provider)
    for model in (model_id, base['embed_model_id']):
        rate = await admin.post(
            f'/api/models/{model}/rate-cards',
            json={
                'billing_mode': 'token',
                'input_price': '0.000001',
                'output_price': '0.000001',
            },
        )
        assert rate.status_code == 201, rate.text
    agent = await published(admin, model_id, knowledge_base_ids=[base['id']])
    key = await issue_agent_key(admin, agent)
    headers = {'Authorization': 'Bearer ' + key['api_key']}
    endpoint = f'/v1/agents/{agent["id"]}/chat/completions'
    body = {
        'user': 'test-user',
        'message': 'Which port?',
        'client_request_id': str(uuid4()),
        'stream': stream,
        'stream_options': {'include_progress': progress},
    }
    async with asyncio.TaskGroup() as group:
        first = group.create_task(admin.post(endpoint, headers=headers, json=body))
        async with asyncio.timeout(10):
            while True:
                async with app.state.container.database.sessions() as session:
                    intent_id = await session.scalar(
                        select(RetrievalIntent.id).where(RetrievalIntent.resource_id == UUID(agent['id']))
                    )
                if intent_id is not None:
                    break
                await asyncio.sleep(0.02)
        assert not first.done()
        finished = await finish_preparation(
            admin,
            app,
            {
                'id': str(intent_id),
                'polling_url': f'/v1/agents/{agent["id"]}/preparations/{intent_id}',
            },
            headers,
        )
        assert finished['run']['status'] == 'completed'
        response = await asyncio.wait_for(first, 10)
    calls = len(provider.requests)
    replay = await admin.post(endpoint, headers=headers, json=body)
    completion_id = 'chatcmpl-' + UUID(finished['run']['id']).hex
    for reply in (response, replay):
        assert reply.status_code == 200, reply.text
        if stream:
            assert reply.headers['content-type'].startswith('text/event-stream')
            payloads = [line[6:] for line in reply.text.splitlines() if line.startswith('data: ')]
            assert payloads[-1] == '[DONE]'
            frames = [json.loads(payload) for payload in payloads[:-1]]
            progress_frames = [frame for frame in frames if 'phase' in frame]
            if progress:
                if reply is response:
                    assert reply.text.startswith('event: progress\n')
                    assert progress_frames[0]['phase'] == 'knowledge_preparation'
                    assert progress_frames[0]['status'] == 'queued'
                else:
                    assert all(frame['phase'] == 'generation' for frame in progress_frames)
                assert progress_frames[-1] == {'phase': 'generation', 'status': 'completed'}
            else:
                assert not progress_frames
            frames = [frame for frame in frames if 'choices' in frame]
            assert all(frame['id'] == completion_id for frame in frames)
            assert ''.join(frame['choices'][0]['delta'].get('content', '') for frame in frames) == '你好'
        else:
            assert reply.json()['id'] == completion_id
            assert reply.json()['choices'][0]['message']['content'] == '你好'
    lookup = endpoint.removesuffix('/chat/completions') + '/requests/' + body['client_request_id']
    usable = await admin.get(lookup, headers=headers, params={'user': body['user']})
    assert usable.status_code == 200 and usable.json()['run'] == finished['run'], usable.text
    assert len(provider.requests) == calls


async def test_work_selection_rechecks_knowledge_availability(
    admin: httpx.AsyncClient,
    app: FastAPI,
    provider: ProviderServer,
    model_id: str,
) -> None:
    from tests.core.legacy_work import published

    base = await ready_base(admin, app, provider)
    agent = await published(admin, model_id, knowledge_base_ids=[base['id']])
    await admin.patch(f'/api/models/{base["embed_model_id"]}', json={'enabled': False})
    response = await legacy_work_request(
        admin,
        'POST',
        '/api/work/tasks',
        json={
            'goal': 'Use knowledge',
            'agent_ids': [agent['id']],
            'active_agent_id': agent['id'],
            'client_request_id': str(uuid4()),
        },
    )
    assert response.status_code == 404, response.text


async def test_rebuild_is_atomic_and_cleanup_does_not_require_live_embedding(
    admin: httpx.AsyncClient,
    app: FastAPI,
    provider: ProviderServer,
) -> None:
    base = await ready_base(admin, app, provider)
    endpoint = f'/api/knowledge/bases/{base["id"]}'
    bad = await source(admin, 'broken.pdf', b'%PDF-1.7\ntruncated document')
    failed = await finish_job(
        admin,
        app,
        (
            await admin.post(
                endpoint + '/documents',
                json={
                    'file_ids': [bad['id']],
                    'client_request_id': str(uuid4()),
                },
            )
        ).json(),
    )
    assert failed['status'] == 'failed'
    assert failed['document_results'][0]['error']['code'] == 'invalid_document'
    failed_document_id = failed['document_results'][0]['document_id']
    previous = (await admin.get(endpoint)).json()
    await admin.patch(f'/api/models/{base["embed_model_id"]}', json={'upstream_model': 'embedding-v2'})
    query = await admin.post(endpoint + '/query', json={'query': 'port', 'client_request_id': str(uuid4())})
    assert query.status_code == 409 and query.json()['error']['code'] == 'knowledge_reindex_required'
    rebuilt = await finish_job(
        admin,
        app,
        (
            await admin.post(
                endpoint + '/rebuild',
                json={
                    'expected_version': previous['version'],
                    'client_request_id': str(uuid4()),
                },
            )
        ).json(),
    )
    assert rebuilt['status'] == 'failed', str(rebuilt)
    assert (await admin.get(endpoint)).json()['active_revision'] == previous['active_revision']
    await admin.patch(f'/api/models/{base["embed_model_id"]}', json={'enabled': False})
    document = next(
        item for item in (await admin.get(endpoint + '/documents')).json()['items'] if item['id'] == failed_document_id
    )
    count = len(provider.requests)
    removed = await admin.request(
        'DELETE',
        endpoint + '/documents/' + document['id'],
        json={
            'expected_version': document['version'],
            'client_request_id': str(uuid4()),
        },
    )
    assert removed.status_code == 202, removed.text
    removed = await finish_job(admin, app, removed.json())
    assert removed['status'] == 'completed', str(removed)
    assert len(provider.requests) == count
    await admin.patch(f'/api/models/{base["embed_model_id"]}', json={'enabled': True})
    current = (await admin.get(endpoint)).json()
    rebuilt = await finish_job(
        admin,
        app,
        (
            await admin.post(
                endpoint + '/rebuild',
                json={
                    'expected_version': current['version'],
                    'client_request_id': str(uuid4()),
                },
            )
        ).json(),
    )
    assert rebuilt['status'] == 'completed', str(rebuilt)


async def test_failed_rechunk_keeps_old_active_document_and_real_preview(
    admin: httpx.AsyncClient,
    app: FastAPI,
    provider: ProviderServer,
) -> None:
    base = await ready_base(admin, app, provider)
    endpoint = f'/api/knowledge/bases/{base["id"]}'
    document = (await admin.get(endpoint + '/documents')).json()['items'][0]
    previous = (await admin.get(endpoint)).json()['active_revision']
    provider.embedding_zero = True
    job = (
        await admin.post(
            endpoint + '/documents/' + document['id'] + '/rechunk',
            json={
                'expected_version': document['version'],
                'chunk_size': 500,
                'chunk_overlap': 100,
                'client_request_id': str(uuid4()),
            },
        )
    ).json()
    failed = await finish_job(admin, app, job)
    assert failed['status'] == 'failed', str(failed)
    current = (await admin.get(endpoint + '/documents')).json()['items'][0]
    assert current['status'] == 'failed' and current['active_revision'] == document['active_revision']
    assert (await admin.get(endpoint)).json()['active_revision'] == previous
    preview = await admin.get(endpoint + '/documents/' + document['id'] + '/preview')
    assert preview.status_code == 200 and preview.json()['text'] == 'The service listens on port 8080.'
    assert preview.json()['chunk_count'] == 1
    provider.embedding_zero = False


async def test_retrieval_deadline_is_persisted_before_blocking_sdk_drain(
    admin: httpx.AsyncClient,
    app: FastAPI,
    provider: ProviderServer,
) -> None:
    import asyncio
    import threading
    from datetime import timedelta

    from zhiheng.modules.knowledge.adapters.milvus import drain_thread
    from zhiheng.modules.knowledge.orm import RetrievalIntent
    from zhiheng.shared.time import utcnow

    base = await ready_base(admin, app, provider)
    container = app.state.container
    response = await admin.post(
        f'/api/knowledge/bases/{base["id"]}/query',
        json={'query': 'Which port?', 'client_request_id': str(uuid4())},
    )
    assert response.status_code == 202, response.text
    intent = response.json()
    await container.knowledge_preparation.tick(UUID(intent['id']))
    async with container.database.sessions() as session:
        pending = list(await session.scalars(select(Run.id).where(Run.status == 'pending')))
    for run_id in pending:
        await execute_run(container, run_id)
    started, release, closed = threading.Event(), threading.Event(), threading.Event()

    class BlockingVectors(VectorFixture):
        async def search(self, *args, **kwargs) -> list[dict[str, Any]]:
            assert kwargs['timeout_seconds'] <= 0.3

            def operation() -> list[dict[str, Any]]:
                started.set()
                try:
                    release.wait(4)
                    return []
                finally:
                    closed.set()

            return await drain_thread(operation)

    container.knowledge_preparation.vectors = BlockingVectors()
    async with container.database.sessions.begin() as session:
        row = await session.get(RetrievalIntent, UUID(intent['id']))
        row.deadline = utcnow() + timedelta(seconds=0.3)
    task = asyncio.create_task(container.knowledge_preparation.tick(UUID(intent['id'])))
    try:
        assert await asyncio.to_thread(started.wait, 1)
        await asyncio.sleep(0.4)
        failed = (await admin.get(f'/api/knowledge/preparations/{intent["id"]}')).json()
        assert failed['status'] == 'failed' and failed['error']['code'] == 'knowledge_timeout', str(failed)
        assert not task.done() and not closed.is_set()
    finally:
        release.set()
        await asyncio.wait_for(task, 2)
    assert closed.is_set()
    async with container.database.sessions() as session:
        assert await session.scalar(select(Run.id).where(Run.resource_type == 'agent_preview')) is None


async def test_concurrent_prepare_and_rejected_final_admission_keep_one_paid_child(
    admin: httpx.AsyncClient,
    app: FastAPI,
    provider: ProviderServer,
    model_id: str,
) -> None:
    import asyncio

    base = await ready_base(admin, app, provider)
    container = app.state.container
    from tests.core.legacy_work import published

    agent = await published(admin, model_id, knowledge_base_ids=[base['id']])
    endpoint = f'/api/agents/{agent["id"]}/preview'
    body = {
        'messages': [{'role': 'user', 'content': 'Which port?'}],
        'client_request_id': str(uuid4()),
    }
    replies = await asyncio.gather(admin.post(endpoint, json=body), admin.post(endpoint, json=body))
    assert [reply.status_code for reply in replies] == [202, 202]
    intents = [reply.json() for reply in replies]
    assert intents[0]['id'] == intents[1]['id']
    intent_id = UUID(intents[0]['id'])
    await container.knowledge_preparation.tick(intent_id)
    async with container.database.sessions() as session:
        children = list(await session.scalars(select(Run.id).where(Run.status == 'pending')))
    assert len(children) == 1
    await execute_run(container, children[0])
    document = (await admin.get(f'/api/knowledge/bases/{base["id"]}/documents')).json()['items'][0]
    changed = await admin.patch(
        f'/api/files/{document["file_id"]}', json={'expected_version': 1, 'display_name': 'Changed source'}
    )
    assert changed.status_code == 200, changed.text
    await container.knowledge_preparation.tick(intent_id)
    failed = (await admin.get(f'/api/knowledge/preparations/{intent_id}')).json()
    assert failed['status'] == 'failed' and failed['run'] is None
    assert failed['error']['code'] == 'knowledge_preparation_stale', str(failed)
    replay = await admin.post(endpoint, json=body)
    assert replay.status_code == 202 and replay.json()['id'] == str(intent_id)
    assert replay.json()['status'] == 'failed'
    assert len(provider.requests) == 2
    async with container.database.sessions() as session:
        assert await session.scalar(select(Run.id).where(Run.resource_type == 'agent_preview')) is None


pytestmark = pytest.mark.usefixtures('member_knowledge_permissions')
