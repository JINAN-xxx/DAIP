from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.core.integration.test_assistant_langchain import assistant, execute, send
from tests.core.integration.test_assistant_plaza import approve_plaza
from tests.core.integration.test_builtin_role_migration import _version
from tests.core.integration.test_skills import install
from tests.core.permission_support import account, grants
from tests.core.provider import ProviderServer
from tests.core.unit.test_skill_package import archive, markdown
from zhiheng.bootstrap.migrations import migrate
from zhiheng.bootstrap.settings import Settings
from zhiheng.modules.agents.public import AgentConfig
from zhiheng.modules.identity.public import IdentityService
from zhiheng.modules.skills.orm import Skill, SkillRevision
from zhiheng.modules.skills.public import SkillService, require_frozen_available, resolve_selection
from zhiheng.runtime.orm import Run
from zhiheng.shared.errors import AppError

APPLICATIONS = '/api/skills/platform/applications'


async def apply_skill(client: httpx.AsyncClient, skill: dict) -> httpx.Response:
    return await client.put(
        f'/api/skills/{skill["id"]}/platform',
        json={'expected_version': skill['version'], 'reason': 'Share instructions with the team'},
    )


async def approve_skill(reviewer: httpx.AsyncClient, application: dict) -> httpx.Response:
    return await reviewer.post(f'{APPLICATIONS}/{application["id"]}/review', json={'approve': True})


async def test_upgrade_moves_only_admin_presets_into_a_private_library(settings: Settings) -> None:
    await _version(settings, '0047_platform_skills')
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    skills = SkillService()
    try:
        async with sessions.begin() as session:
            identity = IdentityService()
            root = await identity.create_user(
                session, username='admin', password='platform-test-password', is_admin=True
            )
            other = await identity.create_user(
                session, username='other', password='platform-test-password', is_admin=True
            )
            for owner in (root, other):
                await skills.initialize_admin_library(session, owner.id)
            await session.execute(update(Skill).where(Skill.owner_id.is_not(None)).values(source='builtin'))
            copies = (await session.scalars(select(Skill).where(Skill.owner_id.is_not(None)))).all()
            admin_copy = next(row for row in copies if row.owner_id == root.id and row.slug == 'writing-polish')
            admin_copy.status = 'disabled'
            revisions = {row.id: row.revision_id for row in copies}

        await migrate(settings)
        async with sessions.begin() as session:
            library = await skills.list_skills(session, root.id, source='upload')
            assert library.total == 5 and all(item.source == 'upload' for item in library.items)
            assert next(item for item in library.items if item.id == admin_copy.id).status == 'disabled'
            assert all(item.platform_revision_id is None for item in library.items)
            assert (await skills.list_skills(session, root.id, source='platform')).total == 0
            assert (await skills.list_skills(session, other.id, source='upload')).total == 0
            assert await skills.available(session, other.id) == []
            for skill_id, revision_id in revisions.items():
                row = await session.get(Skill, skill_id)
                revision = await session.get(SkillRevision, revision_id)
                assert row is not None and row.revision_id == revision_id and row.version == 2
                assert (row.deleted_at is not None) == (row.owner_id == other.id)
                assert revision is not None and revision.package_bytes
            selected = next(item for item in library.items if item.status == 'enabled')
            application = await skills.apply_platform(
                session, root, selected.id, selected.version, 'Share instructions'
            )
            await skills.finish_platform_application(
                session, root, application.id, status='approved', load_applicant=identity.principal_for_user
            )
            assert (await skills.list_skills(session, other.id, source='platform')).total == 1
    finally:
        await engine.dispose()


async def test_platform_publication_uses_latest_release_and_preserves_frozen_execution(  # noqa: PLR0915 - verify one continuous publication lifecycle
    admin: httpx.AsyncClient, app: FastAPI
) -> None:
    old = await install(admin, 'manual', 'Original instruction')
    path = f'/api/skills/{old["id"]}/platform'
    detail_path = f'/api/skills/platform/{old["id"]}'
    assert (await admin.get(detail_path)).status_code == 404
    release = await apply_skill(admin, old)
    assert release.status_code == 200 and release.json()['status'] == 'pending', release.text
    assert (await admin.get(detail_path)).status_code == 404
    approved = await approve_skill(admin, release.json())
    assert approved.status_code == 200 and approved.json()['status'] == 'approved', approved.text
    async with account(admin, app, *grants('platform:skills', 'use', 'update')) as (user, _, account_info):
        owner = UUID(account_info['id'])
        visible = (await user.get('/api/skills', params={'source': 'platform'})).json()['items']
        published = next(item for item in visible if item['source'] == 'platform')
        assert published['revision_id'] == old['revision_id']
        detail = await user.get(detail_path)
        assert detail.status_code == 200, detail.text
        assert detail.headers['cache-control'] == 'no-store'
        assert detail.json()['skill'] == published
        assert detail.json()['content'].endswith('Original instruction')
        assert (await user.get(f'/api/skills/{old["id"]}/content')).status_code == 404
        assert (await apply_skill(user, old)).status_code == 403
        available = (await user.get('/api/skills/available')).json()
        key = next(item['slug'] for item in available if item['source'] == 'platform')
        database = app.state.container.database
        async with database.sessions.begin() as session:
            original = await resolve_selection(session, owner, [key])
        assert 'Original instruction' in original.revisions[0].content

        updated = await install(admin, 'manual', 'Updated instruction')
        assert (await user.get(detail_path)).json()['content'].endswith('Original instruction')
        async with database.sessions.begin() as session:
            still_old = await resolve_selection(session, owner, [key])
        assert still_old == original
        application = await apply_skill(admin, updated)
        assert application.status_code == 200, application.text
        assert (await user.get(detail_path)).json()['content'].endswith('Original instruction')
        latest_personal = await install(admin, 'manual', 'Private iteration')
        content_path = f'{APPLICATIONS}/{application.json()["id"]}/content'
        assert (await admin.get(content_path)).json()['content'].endswith('Updated instruction')
        assert (await user.get(content_path)).status_code == 404
        republished = await approve_skill(admin, application.json())
        assert republished.status_code == 200, republished.text
        refreshed = (await user.get(detail_path)).json()
        assert refreshed['skill']['revision_id'] == updated['revision_id']
        assert refreshed['content'].endswith('Updated instruction')
        async with database.sessions.begin() as session:
            latest = await resolve_selection(session, owner, [key])
            await require_frozen_available(session, owner, original)
            package = await app.state.container.skills.frozen_package(session, owner, original.revisions[0])
        assert 'Updated instruction' in latest.revisions[0].content
        assert 'Original instruction' in package.content

        latest_personal = (await admin.get(f'/api/skills/{latest_personal["id"]}')).json()
        pending = await apply_skill(admin, latest_personal)
        assert pending.status_code == 200, pending.text
        hide = await admin.request('DELETE', path, json={'expected_revision_id': updated['revision_id']})
        assert hide.status_code == 204, hide.text
        assert (await approve_skill(admin, pending.json())).status_code == 409
        assert (await user.get(detail_path)).status_code == 404
        assert key not in {item['slug'] for item in (await user.get('/api/skills/available')).json()}
        async with database.sessions.begin() as session:
            with pytest.raises(AppError, match='所选技能不存在或已停用'):
                await resolve_selection(session, owner, [key])


async def test_approval_notices_show_only_authorized_pending_items_and_own_outcomes(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str
) -> None:
    notices = '/api/admin/notices/published?include_approvals=true'
    skill = await install(admin, 'notice-skill', 'Private skill instructions')
    skill_application = await apply_skill(admin, skill)
    assert skill_application.status_code == 200, skill_application.text
    agent = await assistant(admin, model_id, name='Notice assistant', system_prompt='Private assistant prompt')
    plaza = '/api/agents/plaza/applications'
    assistant_application = await admin.put(
        f'/api/agents/{agent["id"]}/plaza',
        json={
            'expected_version': agent['version'],
            'department_id': None,
            'allow_knowledge': False,
            'reason': 'Test notifications',
        },
    )
    assert assistant_application.status_code == 200, assistant_application.text
    reader = grants('platform:agents') | grants('platform:skills')
    async with account(admin, app, *reader) as (member, _, _):
        assert (await member.get(notices)).json()['approvals'] == []

    reviewer_grants = grants('platform:agents', 'plaza_review') | grants('platform:skills', 'platform_review')
    async with account(admin, app, *reviewer_grants) as (reviewer, _, reviewer_account):
        response = await reviewer.get(notices)
        assert response.status_code == 200 and response.headers['cache-control'] == 'private, no-store'
        assert {(row['module'], row['view']) for row in response.json()['approvals']} == {
            ('agents', 'review'),
            ('skills', 'review'),
        }
        assert 'Private' not in response.text
        for queue in [plaza, APPLICATIONS]:
            result = await reviewer.get(queue, params={'review': True})
            assert result.status_code == 200, result.text
            assert result.json()[0]['owner_name'] == result.json()[0]['owner_username'] == 'admin'
            assert result.json()[0]['reviewer_name'] == ''

        approved = await approve_skill(reviewer, skill_application.json())
        assert approved.status_code == 200, approved.text
        rejected = await reviewer.post(
            f'{plaza}/{assistant_application.json()["id"]}/review',
            json={'approve': False, 'department_id': None, 'note': '还需补充范围'},
        )
        assert rejected.status_code == 200, rejected.text
        assert (await reviewer.get(notices)).json()['approvals'] == []
        for decision in (approved, rejected):
            assert decision.json()['reviewer_username'] == reviewer_account['username']
            assert decision.json()['reviewed_at']

    removed = await admin.delete(
        f'/api/admin/users/{reviewer_account["id"]}',
        params={'expected_version': reviewer_account['version']},
        headers={'content-type': 'application/json'},
    )
    assert removed.status_code == 204, removed.text
    for queue in (plaza, APPLICATIONS):
        result = await admin.get(queue, params={'review': True})
        assert result.status_code == 200, result.text
        record = result.json()[0]
        assert record['reviewer_name'] == record['reviewer_username'] == reviewer_account['username']
        assert record['reviewed_at']
        mine = (await admin.get(queue)).json()[0]
        assert mine['reviewer_username'] == ''
        assert mine['reviewer_name'] == (reviewer_account['username'] if queue == plaza else '')

    own = (await admin.get(notices)).json()['approvals']
    assert {(row['module'], row['view'], row['title']) for row in own} == {
        ('agents', 'mine', '智能助手上架已驳回'),
        ('skills', 'mine', '技能上架已通过'),
    }
    assert any('还需补充范围' in row['content'] for row in own)
    assert (await admin.get('/api/admin/notices/published')).json()['approvals'] == []


async def test_multifile_platform_skill_shares_only_its_approved_package(
    admin: httpx.AsyncClient, app: FastAPI
) -> None:
    slug = 'meeting-organizer'
    script_path = 'scripts/organize.js'
    script = b'module.exports = input => input.trim()'
    entries = [('SKILL.md', markdown(slug)), (script_path, script), ('_meta.json', b'{}')]
    package = archive(entries)
    prepared = await admin.post(
        '/api/skills/import/prepare?filename=meeting-organizer.zip',
        content=package,
        headers={'content-type': 'application/octet-stream'},
    )
    assert prepared.status_code == 201, prepared.text
    installed = await admin.post(f'/api/skills/import/{prepared.json()["draft_id"]}/confirm', json={})
    assert installed.status_code == 201, installed.text
    skill = installed.json()
    assert skill['file_count'] == 3
    submitted = await apply_skill(admin, skill)
    assert submitted.status_code == 200, submitted.text
    pending = submitted.json()
    review_path = f'{APPLICATIONS}/{pending["id"]}/package'
    await install(admin, slug, 'Private draft')

    async with account(admin, app, *grants('platform:skills', 'platform_review')) as (reviewer, _, _):
        download = await reviewer.get(review_path)
        assert download.status_code == 200 and download.content == package
        assert download.headers['content-disposition'].startswith('attachment;')
        assert (await approve_skill(reviewer, pending)).status_code == 200

    async with account(admin, app, *grants('platform:skills', 'use')) as (member, _, info):
        assert (await member.get(review_path)).status_code == 403
        public = (await member.get(f'/api/skills/platform/{skill["id"]}')).json()['skill']
        assert public['file_count'] == 3 and public['revision_id'] == skill['revision_id']
        container = app.state.container
        owner = UUID(info['id'])
        async with container.database.sessions.begin() as session:
            selected = await resolve_selection(session, owner, [public['slug']])
            resolved = await container.skills.frozen_package(session, owner, selected.revisions[0])
        assert dict(resolved.files) == dict(entries)


async def test_skill_applicant_and_review_permissions_are_independent(admin: httpx.AsyncClient, app: FastAPI) -> None:
    catalog = await admin.get('/api/admin/permissions')
    assert catalog.status_code == 200, catalog.text
    labels = {item['code']: item['label'] for item in catalog.json()['items']}
    assert labels['platform:skills:platform_publish'] == '申请上架'
    assert labels['platform:skills:platform_review'] == '上架审批'
    other = await install(admin, 'other-skill')
    initial = grants('platform:skills', 'create', 'update')
    async with account(admin, app, *initial) as (publisher, role, _):
        skill = await install(publisher, 'owned-skill')
        assert (await apply_skill(publisher, skill)).status_code == 403
        role_path = f'/api/admin/roles/{role["id"]}'
        authorized = await admin.patch(
            role_path,
            json={
                'permissions': sorted(initial | {'platform:skills:platform_publish'}),
                'expected_version': role['version'],
            },
        )
        assert authorized.status_code == 200, authorized.text
        assert (await apply_skill(publisher, other)).status_code == 404
        application = await apply_skill(publisher, skill)
        assert application.status_code == 200, application.text
        info = application.json()
        assert (await publisher.get(APPLICATIONS)).json()[0]['id'] == info['id']
        assert (await publisher.get(APPLICATIONS, params={'review': True})).status_code == 403
        assert (await approve_skill(publisher, info)).status_code == 403
        assert (await admin.post(f'{APPLICATIONS}/{info["id"]}/withdraw', json={})).status_code == 404

        async with account(admin, app, *grants('platform:skills', 'platform_review')) as (reviewer, _, _):
            assert (await apply_skill(reviewer, skill)).status_code == 403
            queue = (await reviewer.get(APPLICATIONS, params={'review': True})).json()
            assert queue[0]['id'] == info['id'] and queue[0]['owner_name']
            path = f'{APPLICATIONS}/{info["id"]}/review'
            assert (await reviewer.post(path, json={'approve': False, 'note': '  '})).status_code == 422
            failed = await reviewer.post(path, json={'approve': False, 'note': '请补充使用说明'})
            assert failed.status_code == 200 and failed.json()['status'] == 'rejected', failed.text
            own_result = (await publisher.get(APPLICATIONS)).json()[0]
            assert own_result['review_note'] == '请补充使用说明'
            assert own_result['reviewer_name'] == failed.json()['reviewer_name']
            assert own_result['reviewer_name'] and own_result['reviewer_username'] == ''

        pending = (await apply_skill(publisher, skill)).json()
        withdrawn = await publisher.post(f'{APPLICATIONS}/{pending["id"]}/withdraw', json={})
        assert withdrawn.status_code == 200 and withdrawn.json()['status'] == 'withdrawn', withdrawn.text
        assert (await approve_skill(admin, pending)).status_code == 409

        pending = (await apply_skill(publisher, skill)).json()
        revoked = await admin.patch(
            role_path, json={'permissions': sorted(initial), 'expected_version': authorized.json()['version']}
        )
        assert revoked.status_code == 200, revoked.text
        approval = await approve_skill(admin, pending)
        assert approval.status_code == 409 and approval.json()['error']['code'] == 'skill_applicant_forbidden'
        assert (await admin.get(f'/api/skills/platform/{skill["id"]}')).status_code == 404


async def test_platform_skill_is_selectable_in_work_and_runs_in_plaza_assistant(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str, provider: ProviderServer
) -> None:
    instruction = 'PLATFORM SKILL TEST INSTRUCTION'
    skill = await install(admin, 'reference-workflow', instruction)
    application = await apply_skill(admin, skill)
    assert application.status_code == 200, application.text
    published = await approve_skill(admin, application.json())
    assert published.status_code == 200, published.text
    available = (await admin.get('/api/skills/available')).json()
    slug = next(item['slug'] for item in available if item['source'] == 'platform' and item['id'] == skill['id'])
    agent = await assistant(admin, model_id, skill_slugs=[slug])
    base = f'/api/agents/{agent["id"]}'
    promoted = await approve_plaza(admin, admin, base, agent['version'])
    assert promoted.status_code == 200, promoted.text

    async with account(admin, app, *grants('platform:agents', 'use')) as (member, _, _):
        chat = await member.post(f'{base}/conversations?plaza=true', json={'client_request_id': str(uuid4())})
        assert chat.status_code == 201, chat.text
        run = await send(member, agent['id'], chat.json()['id'], 'Hi')
        await execute(app, run['id'])
        assert any(
            instruction in str(message['content'])
            for message in provider.requests[-1]['messages']
            if message['role'] == 'system'
        )

    permissions = grants('platform:skills', 'use') | grants('platform:work', 'create', 'use')
    async with account(admin, app, *permissions) as (worker, _, _):
        options = await worker.get('/api/work/options')
        assert options.status_code == 200, options.text
        assert slug in {item['slug'] for item in options.json()['skills']}
        request_id = str(uuid4())
        goal = 'Check routing'
        task = await worker.post(
            '/api/work/tasks',
            json={'client_request_id': request_id, 'model_id': model_id, 'goal': goal, 'skill_slugs': [slug]},
        )
        assert task.status_code == 201, task.text
        run = await worker.post(
            f'/api/work/tasks/{task.json()["id"]}/runs',
            json={'client_request_id': request_id, 'expected_version': task.json()['version'], 'message': goal},
        )
        assert run.status_code == 202, run.text
        async with app.state.container.database.sessions() as session:
            accepted = await session.get(Run, UUID(run.json()['id']))
            assert accepted is not None
            assert accepted.payload['skills'][0]['revision_id'] == skill['revision_id']


async def test_private_skill_is_used_only_through_its_published_assistant(
    admin: httpx.AsyncClient, app: FastAPI, model_id: str, provider: ProviderServer
) -> None:
    marker = 'OWNER PRIVATE ASSISTANT SKILL'
    skill = await install(admin, 'private-assistant-workflow', marker)
    agent = await assistant(admin, model_id, skill_slugs=[skill['slug']])
    base = f'/api/agents/{agent["id"]}'
    published = await approve_plaza(admin, admin, base, agent['version'])
    assert published.status_code == 200, published.text

    async with account(admin, app, *grants('platform:agents', 'use'), *grants('platform:skills')) as (visitor, _, _):
        library = (await visitor.get('/api/skills', params={'source': 'upload'})).json()
        assert all(item['id'] != skill['id'] for item in library['items'])
        skill_path = f'/api/skills/{skill["id"]}'
        assert (await visitor.get(skill_path)).status_code == 404
        assert (await visitor.get(f'{skill_path}/content')).status_code == 404
        assert (await visitor.get(f'{skill_path}/references')).status_code == 404
        chat = await visitor.post(f'{base}/conversations?plaza=true', json={'client_request_id': str(uuid4())})
        assert chat.status_code == 201, chat.text
        assert marker not in chat.text and skill['slug'] not in chat.text
        run = await send(visitor, agent['id'], chat.json()['id'], 'Hi')
        await execute(app, run['id'])
        done = await visitor.get(f'/api/runs/{run["id"]}')
        assert done.status_code == 200, done.text
        assert done.json()['status'] == 'completed' and marker not in done.text
        assert any(marker in str(message['content']) for message in provider.requests[-1]['messages'])

        queued = await send(visitor, agent['id'], chat.json()['id'], 'Follow-up')
        refs = (await admin.get(f'{skill_path}/references')).json()['references']
        assert {'agent', 'plaza_agent', 'run'} <= {row['kind'] for row in refs}
        assert any(row['kind'] == 'run' and row['id'] is None and row['path'] is None for row in refs)
        disabled = await admin.patch(
            f'{skill_path}/status', json={'status': 'disabled', 'expected_version': skill['version']}
        )
        assert disabled.status_code == 409, disabled.text
        conflict = disabled.json()['error']
        assert conflict['code'] == 'skill_assistant_referenced'
        assert {row['kind'] for row in conflict['details']['references']} == {'agent', 'plaza_agent'}
        await execute(app, queued['id'])
        follow_up = (await visitor.get(f'/api/runs/{queued["id"]}')).json()
        assert follow_up['status'] == 'completed'

        config = {key: value for key, value in agent.items() if key in AgentConfig.model_fields}
        updated = await admin.patch(
            base, json={**config, 'skill_slugs': [], 'expected_version': published.json()['version']}
        )
        assert updated.status_code == 200, updated.text
        refs = (await admin.get(f'{skill_path}/references')).json()['references']
        assert {row['kind'] for row in refs} == {'plaza_agent'}
        assert refs[0]['path'] == f'/agents/{agent["id"]}'
        blocked = await admin.patch(
            f'{skill_path}/status', json={'status': 'disabled', 'expected_version': skill['version']}
        )
        assert blocked.status_code == 409
        assert blocked.json()['error']['details']['references'] == refs
        removed = await admin.request('DELETE', skill_path, json={})
        assert removed.status_code == 409
        assert removed.json()['error']['details']['references'] == refs

        republished = await approve_plaza(admin, admin, base, updated.json()['version'])
        assert republished.status_code == 200, republished.text
        disabled = await admin.patch(
            f'{skill_path}/status', json={'status': 'disabled', 'expected_version': skill['version']}
        )
        assert disabled.status_code == 200 and disabled.json()['status'] == 'disabled'
