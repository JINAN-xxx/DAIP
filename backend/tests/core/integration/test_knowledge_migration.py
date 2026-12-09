"""Preserve schema6 history and reject unfrozen legacy chat before provider execution."""

from typing import Any
from uuid import UUID, uuid4

import httpx
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.engine import Connection

from daip.bootstrap.migrations import migrate, migration_directory
from daip.bootstrap.schema import schema_metadata
from daip.infrastructure.database import SCHEMA_REVISION
from daip.runtime.orm import Run
from daip.worker.execution import execute_run
from tests.core.legacy_schema import reconstruct
from tests.core.schema_support import RETIRED_TABLES, active_migration_context, assert_original_rows


async def test_schema6_history_survives_and_unfrozen_chat_fails_before_provider(
    admin: httpx.AsyncClient,
    app: FastAPI,
    model_id: str,
    provider: Any,
) -> None:
    container = app.state.container
    conversation = (await admin.post('/api/chat/conversations', json={})).json()
    body = {'message': 'original schema6 request', 'model_id': model_id, 'client_request_id': str(uuid4())}
    endpoint = f'/api/chat/conversations/{conversation["id"]}/runs'
    admitted = (await admin.post(endpoint, json=body)).json()
    async with container.database.sessions.begin() as session:
        run = await session.get(Run, UUID(admitted['id']))
        payload = dict(run.payload)
        payload.pop('execution_timeout_seconds', None)
        payload.pop('execution_deadline', None)
        run.payload = payload
    config = Config()
    config.set_main_option('script_location', str(migration_directory()))

    def downgrade(connection: Connection) -> None:
        config.attributes['connection'] = connection
        command.upgrade(config, '0006_files')

    async with container.database.engine.begin() as connection:
        await reconstruct(connection, downgrade)
        columns = (
            await connection.execute(
                text(
                    "SELECT table_name,column_name,udt_name,is_nullable FROM information_schema.columns WHERE table_schema='public' AND table_name!='alembic_version' ORDER BY table_name,ordinal_position"
                )
            )
        ).all()
        tables = sorted({column[0] for column in columns})
        snapshots = {
            table: (await connection.execute(text(f'SELECT to_jsonb(t)::text FROM {table} t ORDER BY 1')))
            .scalars()
            .all()
            for table in tables
        }
    await migrate(container.settings)
    async with container.database.engine.connect() as connection:
        assert await connection.scalar(text('SELECT version_num FROM alembic_version')) == SCHEMA_REVISION
        for table in tables:
            if table in RETIRED_TABLES:
                assert await connection.scalar(text('SELECT to_regclass(:table)'), {'table': table}) is None
                continue
            current = (
                (await connection.execute(text(f'SELECT to_jsonb(t)::text FROM {table} t ORDER BY 1'))).scalars().all()
            )
            assert_original_rows(snapshots[table], current, table)

        def compare(sync: Connection) -> list[Any]:
            return compare_metadata(active_migration_context(sync), schema_metadata())

        assert await connection.run_sync(compare) == []
    await execute_run(container, UUID(admitted['id']))
    replay = await admin.post(endpoint, json=body)
    assert replay.status_code == 202 and replay.json()['id'] == admitted['id']
    snapshot = replay.json()
    assert snapshot['status'] == 'failed'
    assert snapshot['error']['code'] == 'chat_context_unavailable'
    assert snapshot['usage'] == {'status': 'known', 'input_tokens': 0, 'output_tokens': 0}
    assert not provider.requests
    usage = (await admin.get('/api/usage')).json()
    assert usage['reserved_tokens'] == usage['used_tokens'] == 0
    assert len(usage['records']) == 1
    async with container.database.sessions() as session:
        run = await session.get(Run, UUID(admitted['id']))
        assert run is not None and run.payload == payload and not run.provider_started
        record = (
            await session.execute(
                text(
                    'SELECT status,input_tokens,output_tokens,charged_tokens FROM developer_invocations WHERE run_id=:id'
                ),
                {'id': run.id},
            )
        ).one()
        assert tuple(record) == ('known', 0, 0, 0)
        assert (
            await session.scalar(text('SELECT count(*) FROM billing_reservations WHERE run_id=:id'), {'id': run.id})
            == 0
        )
