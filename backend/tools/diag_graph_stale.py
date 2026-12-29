import asyncio
import json

from sqlalchemy import select

from daip.bootstrap.container import Container
from daip.bootstrap.settings import Settings
from daip.modules.knowledge.graph.orm import GraphConfiguration, GraphGeneration
from daip.modules.knowledge.orm import KnowledgeBase


async def main() -> None:
    container = Container(Settings())
    async with container.database.sessions() as session:
        base_row = await session.scalar(select(KnowledgeBase))
        base_id = base_row.id
        config_row = await session.get(GraphConfiguration, base_id)
        print('current config  =', json.dumps({
            'version': config_row.version,
            'llm_model_id': str(config_row.llm_model_id),
            'reasoning_strategy': config_row.reasoning_strategy,
            'timeout_seconds': config_row.timeout_seconds,
            'max_output_tokens': config_row.max_output_tokens,
            'concurrency': config_row.concurrency,
            'active_revision': str(config_row.active_revision),
        }, ensure_ascii=False))
        print('base embed_model_id =', str(base_row.embed_model_id))
        print('base active_revision =', str(base_row.active_revision))
        print('base version         =', base_row.version)

        generation = await session.get(GraphGeneration, config_row.active_revision)
        frozen = generation.frozen
        print('frozen config   =', json.dumps(frozen['config'], ensure_ascii=False))
        print('frozen embed id =', frozen['embedding_binding']['model_id'])
        print('frozen llm id   =', frozen['llm_binding']['model_id'])
        print('frozen base_version =', frozen['base_version'])
        print('frozen base_acl_version =', frozen['base_acl_version'])
        print('frozen index_revision =', frozen['index_revision'])
        print('frozen content_fingerprint =', frozen['content_fingerprint'])


asyncio.run(main())