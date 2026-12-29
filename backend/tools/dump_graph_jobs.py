import asyncio
import json

from sqlalchemy import select

from daip.bootstrap.container import Container
from daip.bootstrap.settings import Settings
from daip.modules.knowledge.graph.orm import GraphJob
from daip.modules.knowledge.graph.service import GraphService


async def main() -> None:
    container = Container(Settings())
    async with container.database.sessions() as session:
        rows = list(await session.scalars(select(GraphJob).order_by(GraphJob.created_at.desc())))
        payload = [
            json.loads(GraphService._info(row).model_dump_json()) for row in rows
        ]
    with open('/tmp/graph_jobs.json', 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=False)
    print('rows', len(payload))


asyncio.run(main())