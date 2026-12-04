"""Read interfaces must work in a database-enforced read-only transaction."""

from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text

from tests.core.integration.test_billing_runtime import prepare
from tests.core.permission_support import account, grants
from zhiheng.modules.billing.orm import CreditAccount, CreditControl, CreditHold, CreditLedger, Invocation
from zhiheng.modules.billing.public import CreditAdjustment
from zhiheng.shared.errors import AppError
from zhiheng.shared.principal import Principal
from zhiheng.shared.time import utcnow


async def test_all_queries_work_read_only_and_missing_accounts_stay_uncreated(app: FastAPI) -> None:
    container = app.state.container
    user_id, missing_id = uuid4(), uuid4()
    actor = Principal(user_id, 'reader', False)
    async with container.database.sessions.begin() as session:
        await session.execute(text('SET TRANSACTION READ ONLY'))
        models = (CreditAccount, CreditControl, CreditHold, CreditLedger)
        before = [await session.scalar(select(func.count()).select_from(model)) for model in models]
        queries = container.credits.queries
        state = await queries.state(session)
        assert not state.enabled and state.version == 0
        summary = await queries.summary(session, user_id)
        assert summary.enabled and summary.version == 0 and summary.available_points == 0
        summaries = await queries.summaries(session, [missing_id, user_id])
        assert [row.user_id for row in summaries] == [missing_id, user_id]
        assert all(row.version == 0 and row.available_points == 0 for row in summaries)
        assert (await queries.ledger(session, actor))['items'] == []
        for status in [None, 'reserved', 'unknown', 'settled']:
            assert (await queries.reservations(session, actor, status=status))['total'] == 0
        after = [await session.scalar(select(func.count()).select_from(model)) for model in models]
        assert after == before
        assert after[0] == 0


async def test_query_permissions_and_invalid_filters_fail_without_writes(app: FastAPI) -> None:
    container = app.state.container
    actor = Principal(uuid4(), 'reader', False)
    async with container.database.sessions.begin() as session:
        await session.execute(text('SET TRANSACTION READ ONLY'))
        queries = container.credits.queries
        for method in [queries.ledger, queries.reservations]:
            with pytest.raises(AppError) as denied:
                await method(session, actor, user_id=uuid4())
            assert denied.value.status_code == 403
        for values in [{'page': True}, {'page': 0}, {'page_size': 201}]:
            with pytest.raises(AppError) as invalid:
                await queries.ledger(session, actor, **values)
            assert invalid.value.code == 'invalid_pagination'
        with pytest.raises(AppError) as invalid:
            await queries.reservations(session, actor, status='missing')
        assert invalid.value.code == 'invalid_status'
        assert await session.scalar(select(func.count()).select_from(CreditAccount)) == 0


async def test_query_snapshot_matches_write_result_and_preserves_exact_decimal_json(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    actor = await prepare(admin, app, model_id)
    container = app.state.container
    async with container.database.sessions.begin() as session:
        result = await container.credits.adjust(
            session,
            actor,
            actor.id,
            CreditAdjustment(
                kind='grant', points='0.000000000000000001', reason='Exact projection', client_request_id=uuid4().hex
            ),
        )
    async with container.database.sessions.begin() as session:
        await session.execute(text('SET TRANSACTION READ ONLY'))
        summary = await container.credits.queries.summary(session, actor.id)
        assert summary == result and summary.available_points == Decimal('100.000000000000000001')
        assert summary.model_dump(mode='json')['available_points'] == '100.000000000000000001'
        entries = await container.credits.queries.ledger(session, actor)
        assert entries['total'] == 2
        assert any(row['amount'] == '0.000000000000000001' for row in entries['items'])
    response = await admin.get('/api/billing/me')
    assert response.status_code == 200 and response.json() == result.model_dump(mode='json')
    ledger = await admin.get('/api/billing/me/ledger')
    assert ledger.status_code == 200
    assert {item['operator_name'] for item in ledger.json()['items']} == {'admin'}


async def test_department_usage_searches_named_models_within_recorded_scope(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    department = (await admin.post('/api/admin/departments', json={'name': '测试部门'})).raise_for_status().json()['id']
    child = (
        (await admin.post('/api/admin/departments', json={'name': '下级部门', 'parent_id': department}))
        .raise_for_status()
        .json()['id']
    )
    child_run_id = uuid4()
    model_name = next(model['name'] for model in (await admin.get('/api/models')).json() if model['id'] == model_id)
    run_id, other_run_id = uuid4(), uuid4()
    async with account(admin, app, *grants('platform:usage', 'department_usage')) as (reader, local_role, account_info):
        scoped_user = (
            (
                await admin.patch(
                    f'/api/admin/users/{account_info["id"]}',
                    json={'department_id': department, 'expected_version': account_info['version']},
                )
            )
            .raise_for_status()
            .json()
        )
        async with app.state.container.database.sessions.begin() as session:
            for identifier, scope in ((run_id, UUID(department)), (child_run_id, UUID(child)), (other_run_id, uuid4())):
                session.add(
                    Invocation(
                        run_id=identifier,
                        user_id=UUID(account_info['id']),
                        department_id=scope,
                        model_id=UUID(model_id),
                        source='chat',
                        status='known',
                        reserved_tokens=0,
                        input_tokens=2,
                        output_tokens=3,
                    )
                )
        path = '/api/usage/department'
        results = (await reader.get(path, params={'model_search': model_name.lower()})).raise_for_status().json()
        assert results['total'] == 1 and results['records'][0]['model_name'] == model_name
        assert (await reader.get(path, params={'model_search': '无匹配模型'})).json()['total'] == 0
        assert (await reader.get(f'{path}/{run_id}')).json()['model_name'] == model_name
        assert (await reader.get(f'{path}/{other_run_id}')).status_code == 404

        assert (await reader.get(f'{path}/{child_run_id}')).status_code == 404

        tree_role = (
            (
                await admin.post(
                    '/api/admin/roles',
                    json={
                        'name': '包含下级用量',
                        'permissions': sorted(grants('platform:usage', 'department_usage_tree')),
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        combined_user = (
            (
                await admin.patch(
                    f'/api/admin/users/{account_info["id"]}',
                    json={
                        'expected_version': scoped_user['version'],
                        'role_ids': [local_role['id'], tree_role['id']],
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        broader = (await reader.get(path)).raise_for_status().json()
        assert {item['run_id'] for item in broader['records']} == {str(run_id), str(child_run_id)}
        assert (await reader.get(f'{path}/{child_run_id}')).status_code == 200
        assert (await reader.get(f'{path}/{other_run_id}')).status_code == 404

        (
            await admin.patch(
                f'/api/admin/users/{account_info["id"]}',
                json={
                    'expected_version': combined_user['version'],
                    'role_ids': [local_role['id']],
                },
            )
        ).raise_for_status()
        assert (await reader.get(f'{path}/{child_run_id}')).status_code == 404


async def test_usage_charts_aggregate_filtered_calls_before_pagination(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    department_id = (
        (await admin.post('/api/admin/departments', json={'name': '数据分析'})).raise_for_status().json()['id']
    )
    now = utcnow()
    async with (
        account(admin, app, *grants('platform:usage', 'department_usage')) as (reader, _, owner),
        account(admin, app, *grants('platform:usage')) as (peer, _, member),
    ):
        (
            await admin.patch(
                f'/api/admin/users/{owner["id"]}',
                json={'department_id': department_id, 'expected_version': owner['version']},
            )
        ).raise_for_status()
        async with app.state.container.database.sessions.begin() as session:
            for user, department, source, tokens, ago in [
                (owner, department_id, 'chat', (50, 20), 0),
                (owner, department_id, 'chat', (10, None), 1),
                (member, department_id, 'chat', (15, 5), 0),
                (member, department_id, 'work_turn', (100, 0), 20),
                (member, None, 'chat', (900, 0), 0),
            ]:
                session.add(
                    Invocation(
                        run_id=uuid4(),
                        user_id=UUID(user['id']),
                        department_id=UUID(department) if department else None,
                        model_id=UUID(model_id),
                        source=source,
                        status='unknown' if tokens[1] is None else 'known',
                        reserved_tokens=0,
                        input_tokens=tokens[0],
                        output_tokens=tokens[1],
                        created_at=now - timedelta(days=ago),
                    )
                )
        path = '/api/usage/department'
        filters = {'since': (now - timedelta(days=2)).isoformat(), 'page_size': 1}
        assert (await peer.get(path)).status_code == 403
        first = (await reader.get(path, params=filters)).raise_for_status().json()
        second = (await reader.get(path, params={**filters, 'page': 2, 'member_page': 2})).raise_for_status().json()
        for result in (first, second):
            assert (result['total'], result['members_total'], result['unknown']) == (3, 2, 1)
            assert (result['input_tokens'], result['output_tokens']) == (75, 25)
            assert len(result['records']) == 1
            record = result['records'][0]
            names = {owner['id']: owner['username'], member['id']: member['username']}
            assert record['user_name'] == names[record['user_id']]
            detail = (await reader.get(f'{path}/{record["run_id"]}')).raise_for_status().json()
            assert detail['user_name'] == record['user_name']
        assert [entry['user_id'] for entry in first['chart_members']] == [owner['id'], member['id']]
        assert second['chart_members'] == first['chart_members']
        assert first['members'] == [
            {
                'user_id': owner['id'],
                'user_name': owner['username'],
                'calls': 2,
                'input_tokens': 60,
                'output_tokens': 20,
            }
        ]
        assert second['members'][0]['user_id'] == member['id']
        assert second['members'][0]['input_tokens'] == 15
        past_end = (await reader.get(path, params={**filters, 'member_page': 3})).raise_for_status().json()
        assert past_end['members'] == [] and past_end['members_total'] == 2

        trend = (
            (await reader.get('/api/usage', params={'include_trend': 'true', 'source': 'chat', 'page_size': 1}))
            .raise_for_status()
            .json()['trend']
        )
        assert len(trend) == 14
        assert sum(day['input_tokens'] for day in trend) == 60
        assert sum(day['output_tokens'] for day in trend) == 20
        unknown = (
            (await reader.get('/api/usage', params={'include_trend': 'true', 'status': 'unknown'}))
            .raise_for_status()
            .json()['trend']
        )
        assert sum(day['input_tokens'] for day in unknown) == 10
        assert sum(day['output_tokens'] for day in unknown) == 0
