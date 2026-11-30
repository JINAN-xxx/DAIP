"""A knowledge query capability may execute governed Embedding without bare inference."""

import asyncio
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from tests.core.billing_support import enable_free_billing
from tests.core.integration.test_knowledge import embedding_model
from tests.core.integration.test_knowledge_failures import finish_job, source
from tests.core.integration.test_knowledge_milvus import real_vectors  # noqa: F401
from tests.core.integration.test_resource_key_scopes import application, issue
from tests.core.provider import ProviderServer
from zhiheng.application.knowledge.preparation import PreparationStart
from zhiheng.modules.billing.orm import Invocation
from zhiheng.runtime.orm import Run
from zhiheng.worker.execution import execute_run


async def issue_query_key(admin: httpx.AsyncClient, owner_app: dict, base_id: str) -> dict:
    application_path = f'/api/developer/applications/{owner_app["id"]}'
    unassigned = await admin.post(
        application_path + '/keys', json={'name': 'Unassigned', 'scopes': ['knowledge:query']}
    )
    assert unassigned.status_code == 422, unassigned.text
    bound = await admin.put(
        application_path + f'/resources/knowledge_base/{base_id}',
        json={'actions': ['query'], 'expected_version': owner_app['version']},
    )
    assert bound.status_code == 200, bound.text
    return await issue(admin, owner_app['id'], scopes=['knowledge:query'])


@pytest.mark.usefixtures('real_vectors')
async def test_query_only_key_runs_original_metered_embedding_with_real_vectors(
    admin: httpx.AsyncClient, app: FastAPI, provider: ProviderServer
) -> None:
    c = app.state.container
    model = await embedding_model(admin, provider)
    response = await admin.post('/api/knowledge/bases', json={'name': 'Resource query', 'embed_model_id': model})
    assert response.status_code == 201, response.text
    base = response.json()
    file = await source(admin, 'resource-query.txt', b'The service listens on port 8080.')
    job = await admin.post(
        f'/api/knowledge/bases/{base["id"]}/documents',
        json={'file_ids': [file['id']], 'client_request_id': str(uuid4())},
    )
    assert job.status_code == 202, job.text
    finished = await finish_job(admin, app, job.json())
    assert finished['status'] == 'completed', finished
    rate = await admin.post(
        f'/api/models/{model}/rate-cards',
        json={'billing_mode': 'token', 'input_price': '0.000001', 'output_price': '0'},
    )
    assert rate.status_code == 201, rate.text
    await enable_free_billing(admin)
    owner_app = await application(admin)
    key = await issue_query_key(admin, owner_app, base['id'])
    external = uuid4()
    async with c.database.sessions.begin() as session:
        caller = await c.resource_access.bearer(session, key['api_key'], scope='knowledge:query')
    async with c.database.sessions.begin() as session:
        # Preflight holds Key/App but leaves KB available until Model/Connection have been locked.
        await c.resource_access.require(session, caller, 'knowledge_base', UUID(base['id']), 'query', lock=False)
        async with c.database.sessions.begin() as other:
            await asyncio.wait_for(
                c.knowledge.authorize_base(other, caller.principal, UUID(base['id']), lock=True), timeout=2
            )
        await c.models.bindings.resolve_many(session, [UUID(model)])
        await c.resource_access.require(session, caller, 'knowledge_base', UUID(base['id']), 'query', lock=True)
        request = await c.resource_access.begin_request(
            session,
            caller,
            'knowledge.query',
            external,
            {'query': 'Which port?'},
            scope='knowledge:query',
            resources=({'kind': 'knowledge_base', 'id': base['id'], 'action': 'query'},),
        )
        prep = await c.knowledge_preparation.start(
            session,
            principal=caller.principal,
            identity=caller.identity,
            body=PreparationStart(
                owner_id=caller.principal.id,
                resource_type='knowledge_query',
                resource_id=UUID(base['id']),
                request_id=request.native_request_id,
                namespace_id=UUID(owner_app['id']),
                value='q' * 64,
                request={'query': 'Which port?'},
                base_ids=[UUID(base['id'])],
                dependencies={},
            ),
        )
        await c.api_requests.complete(
            session, request.id, result_kind='preparation', result_id=prep.id, snapshot={'id': str(prep.id)}
        )
    for _ in range(10):
        await c.knowledge_preparation.tick(prep.id)
        async with c.database.sessions() as session:
            pending = list(await session.scalars(select(Run.id).where(Run.status == 'pending')))
        for run_id in pending:
            await execute_run(c, run_id)
        async with c.database.sessions() as session:
            row = await c.knowledge_preparation.store.get(session, prep.id)
        if row.status in {'completed', 'failed', 'cancelled', 'interrupted'}:
            break
    assert row.status == 'completed' and row.hits, row
    async with c.database.sessions.begin() as session:
        replay = await c.resource_access.begin_request(
            session,
            caller,
            'knowledge.query',
            external,
            {'query': 'Which port?'},
            scope='knowledge:query',
            resources=({'kind': 'knowledge_base', 'id': base['id'], 'action': 'query'},),
        )
        assert replay.id == request.id and replay.result_id == prep.id
        origin = await c.api_requests.origin(session, 'preparation', prep.id)
        assert origin.key_id == UUID(key['id']) and origin.application_id == UUID(owner_app['id'])
        invocations = list(await session.scalars(select(Invocation).where(Invocation.key_id == UUID(key['id']))))
        assert len(invocations) == 2 and {row.operation for row in invocations} == {'embedding', 'rerank'}
        assert all(row.status == 'known' for row in invocations)
        assert next(row for row in invocations if row.operation == 'embedding').charged_tokens > 0
    denied = await admin.post(
        '/v1/embeddings', headers={'Authorization': f'Bearer {key["api_key"]}'}, json={'model': model, 'input': 'hello'}
    )
    assert denied.status_code == 403, denied.text
