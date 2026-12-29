import asyncio
import json

from sqlalchemy import select

from daip.bootstrap.container import Container
from daip.bootstrap.settings import Settings
from daip.modules.knowledge.graph.orm import GraphConfiguration
from daip.modules.knowledge.orm import KnowledgeBase


async def main() -> None:
    container = Container(Settings())
    async with container.database.sessions() as session:
        rows = list(await session.scalars(select(GraphConfiguration)))
        for row in rows:
            print('config', row.base_id, row.version, row.active_revision)
        base_row = await session.scalar(select(KnowledgeBase))
        base_id = base_row.id
        print('base', base_id, base_row.owner_id)
        principal = await container.identity.principal_for_user(session, base_row.owner_id)
        available = await container.graph_sdk.available()
        info = await container.graph.config(session, principal, base_id, available=available)
        print(json.dumps(info.model_dump(mode='json'), ensure_ascii=False, indent=2))


asyncio.run(main())