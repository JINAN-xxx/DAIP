import asyncio
import json
import uuid

from sqlalchemy import select

from daip.bootstrap.container import Container
from daip.bootstrap.settings import Settings
from daip.modules.knowledge.contracts import QueryRequest
from daip.modules.knowledge.orm import KnowledgeBase


async def main() -> None:
    container = Container(Settings())
    async with container.database.sessions() as session:
        base_row = await session.scalar(select(KnowledgeBase))
        base_id = base_row.id
        principal = await container.identity.principal_for_user(session, base_row.owner_id)

    body = QueryRequest(
        client_request_id=uuid.uuid4(),
        query='向量检索的原理是什么',
        top_k=8,
        similarity_threshold=0,
        use_graph=False,
    )
    print('submitting vector query (use_graph=False)...')
    async with container.database.sessions.begin() as session:
        try:
            info = await container.knowledge_preparation.query(session, principal, base_id, body)
            print('STATUS         =', info.status)
            print('ID             =', info.id)
            print('ERROR          =', info.error)
            print('DIAGNOSTICS    =', json.dumps(info.diagnostics if hasattr(info, 'diagnostics') else {}, ensure_ascii=False))
        except Exception as error:
            print('ERROR TYPE     =', type(error).__name__)
            print('ERROR CODE     =', getattr(error, 'code', None))
            print('ERROR STATUS   =', getattr(error, 'status', None))
            print('ERROR MESSAGE  =', error)


asyncio.run(main())