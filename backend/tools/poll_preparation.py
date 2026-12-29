import asyncio
import json
import sys
from uuid import UUID

from sqlalchemy import select

from daip.bootstrap.container import Container
from daip.bootstrap.settings import Settings
from daip.modules.knowledge.orm import KnowledgeBase


async def main() -> None:
    intent_id = UUID(sys.argv[1])
    container = Container(Settings())
    async with container.database.sessions() as session:
        base_row = await session.scalar(select(KnowledgeBase))
        principal = await container.identity.principal_for_user(session, base_row.owner_id)

    for i in range(60):
        await asyncio.sleep(2)
        async with container.database.sessions() as session:
            info = await container.knowledge_preparation.info(session, principal, intent_id)
        status = info.status
        print(f'[{i*2:>3}s] status={status}', end='')
        if info.error:
            print(f' error={info.error.code}: {info.error.message}', end='')
        if hasattr(info, 'diagnostics') and info.diagnostics:
            diag = info.diagnostics
            print(f' diag={json.dumps(diag, ensure_ascii=False)}', end='')
        print()
        if status in {'completed', 'failed', 'cancelled'}:
            if status == 'completed' and hasattr(info, 'hits'):
                print('hits count =', len(info.hits))
            break


asyncio.run(main())