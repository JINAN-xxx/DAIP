import asyncio
import json
import uuid

from sqlalchemy import select

from daip.application.knowledge.graph.retrieval import GraphRetrieval
from daip.bootstrap.container import Container
from daip.bootstrap.settings import Settings
from daip.modules.knowledge.graph.contracts import GraphQueryRequest
from daip.modules.knowledge.orm import KnowledgeBase


async def main() -> None:
    container = Container(Settings())
    async with container.database.sessions() as session:
        base_row = await session.scalar(select(KnowledgeBase))
        base_id = base_row.id
        principal = await container.identity.principal_for_user(session, base_row.owner_id)
    graph = GraphRetrieval(
        container.database, container.graph_jobs, container.graph, container.graph_sdk
    )
    print('graph available =', await graph.available())
    print('graph ready     =', await graph.ready(principal, [base_id]))

    body = GraphQueryRequest(
        client_request_id=uuid.uuid4(),
        query='向量检索的原理是什么',
        mode='hybrid',
        top_k=8,
    )
    info = await graph.submit(principal, base_id, body)
    print('submitted job   =', info.id if info else None)
    if info is None:
        print('SUBMIT RETURNED None -> graph cannot serve')
        return

    for _ in range(120):
        await asyncio.sleep(1.0)
        job = await graph.status(principal, base_id, info.id)
        if job.status not in {'pending', 'running'}:
            break
    print('final status    =', job.status)
    print('phase           =', job.phase)
    print('error           =', job.error)
    result = graph.result(job)
    if result is None:
        print('NO RESULT')
        return
    print('entities        =', len(result.entities))
    print('relationships   =', len(result.relationships))
    print('sources         =', len(result.sources))
    print('diagnostics     =', json.dumps(result.diagnostics, ensure_ascii=False))
    print('context head    =', result.context[:300].replace('\n', ' '))


asyncio.run(main())