import asyncio
import json
import uuid

from sqlalchemy import select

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
    body = GraphQueryRequest(
        client_request_id=uuid.uuid4(),
        query='向量检索的原理是什么',
        mode='hybrid',
        top_k=8,
    )
    try:
        info = await container.graph_jobs.submit(principal, base_id, body, 'query')
        print('submitted job   =', info.id)
        print('job result      =', info.result)
    except Exception as error:
        print('ERROR TYPE      =', type(error).__name__)
        print('ERROR CODE      =', getattr(error, 'code', None))
        print('ERROR STATUS    =', getattr(error, 'status', None))
        print('ERROR MESSAGE   =', error)


asyncio.run(main())