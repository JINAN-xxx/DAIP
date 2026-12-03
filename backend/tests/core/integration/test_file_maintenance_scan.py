"""Storage scans stay bounded while concurrent registration and purge preserve native state."""

import asyncio
import hashlib
from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from sqlalchemy import event, select

from tests.core.storage import age_objects, overwrite_object
from zhiheng.modules.files.orm import FileReconcileIssue, FileRecord
from zhiheng.shared.storage import StorageInspection, StorageStat

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from zhiheng.bootstrap.container import Container
    from zhiheng.shared.principal import Principal


async def _principal(container: 'Container') -> 'Principal':
    async with container.database.sessions() as session:
        users = await container.identity.directory(session, search='admin')
        return await container.identity.principal_for_user(session, users[0].id)


def _record(principal: 'Principal', key: str, index: int, content: bytes = b'bounded') -> FileRecord:
    return FileRecord(
        id=UUID(int=index),
        storage_key=key,
        original_filename=f'{index}.txt',
        display_name=f'{index}.txt',
        size=len(content),
        mime='text/plain',
        sha256=hashlib.sha256(content).hexdigest(),
        owner_id=principal.id,
        uploader_id=principal.id,
        storage_status='normal',
    )


async def test_reconcile_pages_stream_records_and_only_stats_old_orphans(
    app: 'FastAPI', monkeypatch: pytest.MonkeyPatch
) -> None:
    from zhiheng.modules.files import jobs

    container = app.state.container
    principal = await _principal(container)
    monkeypatch.setattr(jobs, 'BATCH_SIZE', 2)
    registered = [await container.files.storage.put(b'bounded') for _ in range(5)]
    orphaned = [await container.files.storage.put(b'orphan') for _ in range(2)]
    recent = await container.files.storage.put(b'recent')
    age_objects(container.files.storage, set(registered + orphaned), monkeypatch)
    async with container.database.sessions.begin() as session:
        session.add_all(_record(principal, key, index + 1) for index, key in enumerate(registered))
    inspected, stated = [], []
    inspect, stat = container.files.storage.inspect, container.files.storage.stat

    async def record_inspect(key: str) -> StorageInspection:
        inspected.append(key)
        return await inspect(key)

    async def record_stat(key: str) -> StorageStat:
        stated.append(key)
        return await stat(key)

    async def no_content_read(key: str) -> bytes:
        raise AssertionError(f'Maintenance must not materialize object bytes: {key}')

    monkeypatch.setattr(container.files.storage, 'inspect', record_inspect)
    monkeypatch.setattr(container.files.storage, 'stat', record_stat)
    monkeypatch.setattr(container.files.storage, 'read', no_content_read)
    for _ in range(4):
        result = await container.file_jobs.run(principal, 'reconcile')
        assert result.status == 'succeeded' and result.scanned <= 4
    assert set(inspected) == set(registered)
    assert set(stated) == set(orphaned) and recent not in stated
    async with container.database.sessions() as session:
        issues = list(await session.scalars(select(FileReconcileIssue)))
    assert {issue.storage_key for issue in issues} == set(orphaned)
    assert all(issue.kind == 'orphan' and issue.size == len(b'orphan') for issue in issues)


async def test_registered_storage_page_uses_one_registration_query(
    app: 'FastAPI', monkeypatch: pytest.MonkeyPatch
) -> None:
    container = app.state.container
    principal = await _principal(container)
    keys = [await container.files.storage.put(b'bounded') for _ in range(7)]
    age_objects(container.files.storage, set(keys), monkeypatch)
    async with container.database.sessions.begin() as session:
        session.add_all(_record(principal, key, index + 1) for index, key in enumerate(keys))
    queries = []

    def record_query(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        if 'WHERE files.storage_key' in statement:
            queries.append(statement)

    async def no_orphan_stat(key: str) -> StorageStat:
        raise AssertionError(f'Registered object must not be checked again as an orphan: {key}')

    monkeypatch.setattr(container.files.storage, 'stat', no_orphan_stat)
    engine = container.database.engine.sync_engine
    event.listen(engine, 'before_cursor_execute', record_query)
    try:
        await container.file_jobs.run(principal, 'reconcile')
    finally:
        event.remove(engine, 'before_cursor_execute', record_query)
    assert len(queries) == 1


@pytest.mark.parametrize('change', ['register', 'refresh'])
async def test_orphan_rechecks_registration_and_age_after_storage_io(
    app: 'FastAPI', monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    container = app.state.container
    principal = await _principal(container)
    key = await container.files.storage.put(b'bounded')
    aged = {key}
    age_objects(container.files.storage, aged, monkeypatch)
    stat = container.files.storage.stat

    async def concurrently_changed(storage_key: str) -> StorageStat:
        if change == 'register':
            stored = await stat(storage_key)
            async with container.database.sessions.begin() as session:
                session.add(_record(principal, storage_key, 1))
            return stored
        aged.discard(storage_key)
        return await stat(storage_key)

    monkeypatch.setattr(container.files.storage, 'stat', concurrently_changed)
    result = await container.file_jobs.run(principal, 'reconcile')
    assert result.status == 'succeeded' and result.changed == 0
    async with container.database.sessions() as session:
        assert await session.scalar(select(FileReconcileIssue.id)) is None


async def test_reconcile_does_not_restore_state_after_concurrent_purge(
    app: 'FastAPI', monkeypatch: pytest.MonkeyPatch
) -> None:
    container = app.state.container
    principal = await _principal(container)
    key = await container.files.storage.put(b'bounded')
    async with container.database.sessions.begin() as session:
        row = _record(principal, key, 1)
        row.status = 'deleted'
        session.add(row)
    started, release = asyncio.Event(), asyncio.Event()
    inspect = container.files.storage.inspect

    async def paused(storage_key: str) -> StorageInspection:
        result = await inspect(storage_key)
        started.set()
        await release.wait()
        return result

    monkeypatch.setattr(container.files.storage, 'inspect', paused)
    running = asyncio.create_task(container.file_jobs.run(principal, 'reconcile'))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        purged = await container.file_jobs.purge(principal, UUID(int=1), 1)
        assert purged.status == 'purged'
    finally:
        release.set()
        await asyncio.wait_for(running, timeout=5)
    async with container.database.sessions() as session:
        current = await session.get(FileRecord, UUID(int=1))
        assert current is not None and current.status == 'purged' and current.storage_status == 'missing'
        assert await session.scalar(select(FileReconcileIssue.id)) is None


async def test_reconcile_and_repair_detect_same_size_corruption_without_reading_content(
    app: 'FastAPI', monkeypatch: pytest.MonkeyPatch
) -> None:
    from zhiheng.modules.files.contracts import IssueAction
    from zhiheng.shared.errors import AppError

    container = app.state.container
    principal = await _principal(container)
    key = await container.files.storage.put(b'bounded')
    async with container.database.sessions.begin() as session:
        session.add(_record(principal, key, 1))
    await overwrite_object(container, key, b'changed')

    async def no_content_read(storage_key: str) -> bytes:
        raise AssertionError(f'Integrity checks must not materialize object bytes: {storage_key}')

    monkeypatch.setattr(container.files.storage, 'read', no_content_read)
    result = await container.file_jobs.run(principal, 'reconcile')
    assert result.changed == 1
    async with container.database.sessions() as session:
        issue = await session.scalar(select(FileReconcileIssue))
        current = await session.get(FileRecord, UUID(int=1))
        assert issue is not None and issue.kind == 'size_or_hash'
        assert current is not None and current.storage_status == 'invalid'
    action = IssueAction(expected_version=issue.version, action='repair')
    with pytest.raises(AppError) as error:
        await container.file_jobs.issue_action(principal, issue.id, action)
    assert error.value.code == 'file_integrity_error'
    await overwrite_object(container, key, b'bounded')
    repaired = await container.file_jobs.issue_action(principal, issue.id, action)
    assert repaired.status == 'resolved'
    async with container.database.sessions() as session:
        current = await session.get(FileRecord, UUID(int=1))
        assert current is not None and current.storage_status == 'normal'


async def test_rescan_projects_observed_size_and_closes_recovered_issues(
    app: 'FastAPI', admin: 'httpx.AsyncClient'
) -> None:
    uploaded = await admin.post(
        '/api/files?filename=scan.txt',
        content=b'1234',
        headers={'content-type': 'application/octet-stream'},
    )
    assert uploaded.status_code == 201, uploaded.text
    file_id = uploaded.json()['id']
    container = app.state.container
    async with container.database.sessions() as session:
        record = await session.get(FileRecord, UUID(file_id))
        assert record is not None
        key = record.storage_key

    async def scan() -> dict:
        response = await admin.post('/api/files/jobs/reconcile', json={})
        assert response.status_code == 200, response.text
        return response.json()

    async def issues(status: str) -> list[dict]:
        response = await admin.get('/api/files/reconcile/issues', params={'status': status})
        assert response.status_code == 200, response.text
        return response.json()

    await overwrite_object(container, key, b'123456789')
    initial = await scan()
    (discovered,) = await issues('open')
    assert discovered['file_id'] == file_id and discovered['kind'] == 'size_or_hash'
    assert discovered['expected_size'] == 4 and discovered['actual_size'] == 9
    assert discovered['job_id'] == initial['id']

    async with container.database.sessions.begin() as session:
        legacy = await session.get(FileReconcileIssue, UUID(discovered['id']))
        assert legacy is not None
        legacy.actual_size = None
    await scan()
    (refreshed,) = await issues('open')
    assert refreshed['id'] == discovered['id'] and refreshed['actual_size'] == 9
    assert refreshed['version'] == discovered['version'] + 1

    await overwrite_object(container, key, b'1234')
    recovery = await scan()
    assert recovery['changed'] == 0
    assert await issues('open') == []
    (resolved,) = await issues('resolved')
    assert resolved['id'] == discovered['id'] and resolved['job_id'] == recovery['id']
    assert resolved['version'] == refreshed['version'] + 1 and resolved['actual_size'] == 9
    assert (await admin.get(f'/api/files/{file_id}')).json()['storage_status'] == 'normal'

    await overwrite_object(container, key, b'123456')
    await scan()
    (recurring,) = await issues('open')
    assert recurring['id'] == discovered['id'] and recurring['actual_size'] == 6
    response = await admin.post(
        f'/api/files/reconcile/issues/{recurring["id"]}/actions',
        json={'action': 'quarantine', 'expected_version': recurring['version']},
    )
    assert response.status_code == 200, response.text
    await overwrite_object(container, key, b'1234')
    await scan()
    assert (await admin.get(f'/api/files/{file_id}')).json()['storage_status'] == 'quarantined'
    (quarantined,) = await issues('quarantined')
    assert quarantined['id'] == discovered['id']
    assert await issues('resolved') == []


async def test_object_storage_outage_does_not_mark_registered_files_missing(
    app: 'FastAPI', monkeypatch: pytest.MonkeyPatch
) -> None:
    from zhiheng.shared.errors import AppError

    container = app.state.container
    principal = await _principal(container)
    key = await container.files.storage.put(b'bounded')
    async with container.database.sessions.begin() as session:
        session.add(_record(principal, key, 1))

    async def unavailable(storage_key: str) -> StorageInspection:
        raise AppError('file_storage_unavailable', '对象存储暂时不可用', 503)

    monkeypatch.setattr(container.files.storage, 'inspect', unavailable)
    with pytest.raises(AppError) as caught:
        await container.file_jobs.run(principal, 'reconcile')
    assert caught.value.code == 'file_storage_unavailable'
    async with container.database.sessions() as session:
        current = await session.get(FileRecord, UUID(int=1))
        assert current.storage_status == 'normal'
        assert await session.scalar(select(FileReconcileIssue.id)) is None
