import asyncio
import hashlib
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from daip.application.work.context import WorkspacePolicy
from daip.application.work.execution import ExecutionProgress
from daip.application.work.snapshots import frozen_skills
from daip.application.work.tools import EMPTY_SHA256, WorkspaceTools
from daip.infrastructure.sandbox import SandboxCommandResult, SandboxFile, SandboxInput
from daip.modules.models.public import ModelToolCall
from daip.modules.skills.public import SkillRevisionValue, SkillSelection
from daip.runtime.contracts import ClaimedRun
from daip.shared.errors import AppError
from daip.shared.principal import Principal

if TYPE_CHECKING:
    from daip.application.work.agent import WorkAgentService


def make_tools(cached: object = None) -> WorkspaceTools:
    principal = Principal(uuid4(), 'owner', False)
    claim = ClaimedRun(uuid4(), 'work_agent', uuid4(), principal.id, uuid4(), {})
    sessions = MagicMock()
    sessions.return_value.__aenter__.return_value = object()
    sessions.begin.return_value.__aenter__.return_value = object()
    context = SimpleNamespace(
        database=SimpleNamespace(sessions=sessions),
        tasks=SimpleNamespace(
            cached_step=AsyncMock(return_value=cached),
            record_step=AsyncMock(),
            latest_workspace_files=AsyncMock(return_value=None),
        ),
        policy=WorkspacePolicy(),
    )
    service = SimpleNamespace(context=context, guard=AsyncMock(return_value=principal))
    return WorkspaceTools(cast('WorkAgentService', service), claim, principal, ExecutionProgress(), AsyncMock())


async def test_frozen_skill_metadata_and_reference_are_available_before_sandbox_starts() -> None:
    tools = make_tools()
    skill = SkillRevisionValue(uuid4(), uuid4(), 'lookup', 'Lookup', 'test-hash', '查阅说明再查询')
    tools.claim.payload['skills'] = frozen_skills(SkillSelection((skill,)))
    package = SimpleNamespace(
        files=(
            ('scripts/requirements.txt', b'requests>=2 # pinned by the skill\n'),
            ('references/lookup.md', b'Lookup'),
        )
    )
    with (
        patch.object(tools, '_skill_package', AsyncMock(return_value=package)),
        patch.object(tools, '_sandbox', AsyncMock()) as sandbox,
    ):
        loaded = await tools._load_skill({'name': 'lookup'})
        assert loaded['data']['requirements'] == {'scripts/requirements.txt': ['requests>=2']}
        reference = await tools._read_file({'path': '/workspace/inputs/skills/lookup/references/lookup.md'})
        assert reference['data']['content'] == 'Lookup'
        sandbox.assert_not_awaited()


def test_skill_preview_omits_unsupported_dependency_entries() -> None:
    assert WorkspaceTools._preview_requirements(b'package @ https://example.com/pkg.whl') == []
    assert WorkspaceTools._preview_requirements(b'-r other.txt') == []


def workspace_state(
    sequence: int,
    files: list[dict[str, object]],
    *,
    failed: tuple[str, ...] = (),
    run_id: object = None,
) -> SimpleNamespace:
    return SimpleNamespace(sequence=sequence, files=files, failed_operations=list(failed), run_id=run_id or uuid4())


@pytest.mark.asyncio
async def test_cached_tool_rejects_changed_arguments_without_replaying() -> None:
    cached = SimpleNamespace(kind='tool', name='write_file', details={'path': 'working/a.txt', 'content': 'old'})
    tools = make_tools(cached)
    with pytest.raises(AppError, match='不同参数') as error:
        await tools.invoke('write_file', {'path': 'working/a.txt', 'content': 'new'}, 'action')
    assert error.value.code == 'idempotency_conflict'
    tools.context.tasks.record_step.assert_not_awaited()


@pytest.mark.asyncio
async def test_cached_plan_restores_progress_and_limits_model_preview() -> None:
    todos = [{'content': '检查资料', 'status': 'pending'}]
    arguments = {'todos': todos}
    cached = SimpleNamespace(
        kind='tool',
        name='write_todos',
        details=WorkspaceTools._tool_details(arguments),
        status='succeeded',
        result={'success': True, 'data': {'todos': todos}, '_workspace_files': []},
    )
    tools = make_tools(cached)
    # A long tool result is paged, while the separately validated plan remains bounded.
    cached.result['data']['additional'] = '内容' * 6000
    result = await tools.invoke('write_todos', arguments, 'plan')
    assert tools.progress.plan == ({'content': '检查资料', 'status': 'pending'},)
    assert result['data']['full_message_id'] == 'plan'
    assert len(result['data']['preview']) == 6000
    assert '_workspace_files' not in result
    tools.context.tasks.record_step.assert_not_awaited()


@pytest.mark.asyncio
async def test_input_staging_retries_after_remote_add_failure() -> None:
    tools = make_tools()
    identifier = uuid4()
    info = SimpleNamespace(original_filename='source.csv')
    tools.context.queries = SimpleNamespace(read=AsyncMock(return_value=(info, b'column\nvalue\n')))
    tools.session = SimpleNamespace(add_input=AsyncMock(side_effect=[AppError('failed', '重试', 503), None]))
    detail = SimpleNamespace(inputs=[SimpleNamespace(file_id=identifier)], artifacts=[])
    with patch.object(tools, '_detail', AsyncMock(return_value=detail)):
        with pytest.raises(AppError):
            await tools._file(str(identifier))
        assert tools.staged == {}
        await tools._file(str(identifier))
    assert tools.session.add_input.await_count == 2
    assert list(tools.staged) == [f'inputs/{identifier.hex}/source.csv']


@pytest.mark.asyncio
async def test_executed_code_with_failed_checkpoint_is_unknown_and_not_replayed() -> None:
    tools = make_tools()
    sandbox = SimpleNamespace(execute=AsyncMock(return_value=SandboxCommandResult(0, 'done', '')))
    with (
        patch.object(tools, '_sandbox', AsyncMock(return_value=sandbox)),
        patch.object(tools, '_snapshot', AsyncMock(side_effect=AppError('storage_unavailable', '保存暂不可用', 503))),
        pytest.raises(AppError) as error,
    ):
        await tools.invoke('run_python', {'code': 'create_file()'}, 'code')
    assert error.value.code == 'work_execution_uncertain'
    statuses = [call.kwargs['status'] for call in tools.context.tasks.record_step.await_args_list]
    assert statuses == ['running', 'unknown']
    step = tools.context.tasks.record_step.await_args.kwargs
    assert step['result']['data']['exit_code'] == 0
    assert step['result']['data']['stdout'] == 'done'
    assert step['result']['snapshot'] == {'status': 'failed'}
    assert step['result']['error']['code'] == 'storage_unavailable'
    tools.context.tasks.cached_step.return_value = SimpleNamespace(**step)
    with pytest.raises(AppError) as replay:
        await tools.invoke('run_python', {'code': 'create_file()'}, 'code')
    assert replay.value.code == 'work_execution_uncertain'
    sandbox.execute.assert_awaited_once()
    assert tools.blocking


@pytest.mark.asyncio
async def test_known_failed_command_preserves_partial_files() -> None:
    tools = make_tools()
    sandbox = SimpleNamespace(execute=AsyncMock(return_value=SandboxCommandResult(1, '', 'bad data')))
    with (
        patch.object(tools, '_sandbox', AsyncMock(return_value=sandbox)),
        patch.object(tools, '_snapshot', AsyncMock()) as snapshot,
    ):
        result = await tools.invoke('run_python', {'code': 'partial_then_fail()'}, 'code')
    assert result['success'] is False
    assert 'text_escaping' not in result
    snapshot.assert_awaited_once()
    assert tools.context.tasks.record_step.await_args.kwargs['status'] == 'failed'


@pytest.mark.asyncio
async def test_empty_checkpoint_files_use_manifest_without_managed_empty_upload() -> None:
    tools = make_tools()
    tools.session = SimpleNamespace(
        snapshot_files=AsyncMock(
            return_value=(
                SandboxInput('working/marker', b''),
                SandboxInput('working/notes.txt', b'notes'),
            )
        )
    )
    identifier = uuid4()
    with patch.object(
        tools, '_register', AsyncMock(return_value=SimpleNamespace(id=identifier, sha256='hash'))
    ) as register:
        await tools._snapshot()
    register.assert_awaited_once_with('working/notes.txt', b'notes', 'work_checkpoint')
    assert tools.workspace_files == [
        {'path': 'working/marker', 'empty': True, 'sha256': EMPTY_SHA256},
        {'path': 'working/notes.txt', 'file_id': str(identifier), 'sha256': 'hash'},
    ]


def prepare_factory(tools: WorkspaceTools) -> SimpleNamespace:
    lease = SimpleNamespace(id=uuid4())
    sandbox = SimpleNamespace(id='sandbox-123', close=AsyncMock())
    tools.context.policy = replace(tools.context.policy, sandbox_image='runtime:test', run_seconds=60)
    tools.context.runs = SimpleNamespace(lock_request=AsyncMock())
    tools.context.tasks.sandbox_slot_count = AsyncMock(return_value=0)
    tools.context.tasks.reserve_sandbox = AsyncMock(return_value=lease)
    tools.context.tasks.bind_sandbox = AsyncMock()
    tools.context.tasks.close_sandbox = AsyncMock()
    tools.context.sandbox = SimpleNamespace(check=AsyncMock(return_value=True), create=AsyncMock(return_value=sandbox))
    return sandbox


@pytest.mark.asyncio
async def test_sandbox_waits_at_capacity_then_reserves_a_freed_slot() -> None:
    tools = make_tools()
    sandbox = prepare_factory(tools)
    tools.context.policy = replace(tools.context.policy, sandbox_max_concurrent=4)
    tools.context.tasks.sandbox_slot_count.side_effect = [4, 3]
    observed = []

    async def project(*_args: object) -> None:
        observed.append(tools.progress.waiting_sandbox)
        if tools.progress.waiting_sandbox:
            tools.context.tasks.reserve_sandbox.assert_not_awaited()
            tools.context.sandbox.create.assert_not_awaited()

    tools.project = project
    with patch.object(tools, '_detail', AsyncMock(return_value=SimpleNamespace(inputs=[]))):
        assert await tools._sandbox() is sandbox

    assert observed == [True, False]
    tools.context.tasks.reserve_sandbox.assert_awaited_once()
    tools.context.sandbox.create.assert_awaited_once()


@pytest.mark.asyncio
async def test_sandbox_wait_can_be_cancelled_without_reserving_a_slot() -> None:
    tools = make_tools()
    prepare_factory(tools)
    tools.context.tasks.sandbox_slot_count.return_value = tools.context.policy.sandbox_max_concurrent
    entered = asyncio.Event()

    async def project(*_args: object) -> None:
        assert tools.progress.waiting_sandbox
        entered.set()

    tools.project = project
    with patch.object(tools, '_detail', AsyncMock(return_value=SimpleNamespace(inputs=[]))):
        task = asyncio.create_task(tools._sandbox())
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert not tools.progress.waiting_sandbox
    tools.context.tasks.reserve_sandbox.assert_not_awaited()
    tools.context.sandbox.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_checkpoint_restores_without_a_file_read() -> None:
    tools = make_tools()
    sandbox = prepare_factory(tools)
    tools.workspace_files = [{'path': 'working/marker', 'empty': True, 'sha256': EMPTY_SHA256}]
    with patch.object(tools, '_detail', AsyncMock(return_value=SimpleNamespace(inputs=[]))):
        assert await tools._sandbox() is sandbox
    assert tools.context.sandbox.create.await_args.kwargs['initial_files'] == (SandboxInput('working/marker', b''),)


@pytest.mark.asyncio
async def test_late_bind_failure_destroys_container_and_records_actual_identity() -> None:
    tools = make_tools()
    sandbox = prepare_factory(tools)
    tools.context.tasks.bind_sandbox.side_effect = AppError('execution_lost', '执行权已丢失', 409)
    with (
        patch.object(tools, '_detail', AsyncMock(return_value=SimpleNamespace(inputs=[]))),
        pytest.raises(AppError),
    ):
        await tools._sandbox()
    sandbox.close.assert_awaited_once()
    cleanup = tools.context.tasks.close_sandbox.await_args.kwargs
    assert cleanup['status'] == 'closed' and cleanup['sandbox_id'] == sandbox.id


@pytest.mark.asyncio
async def test_artifact_and_preview_share_one_registration_transaction() -> None:
    tools = make_tools()
    tools.context.files = SimpleNamespace(
        storage=SimpleNamespace(put=AsyncMock(side_effect=['original-key', 'preview-key']))
    )
    registrations = MagicMock()
    native_session = object()
    registrations.return_value.__aenter__.return_value = native_session
    tools.context.objects = SimpleNamespace(registrations=registrations)
    tools.context.runs = SimpleNamespace(lock_execution=AsyncMock())
    tools.context.tasks.record_artifact = AsyncMock(return_value='artifact')
    info, preview = SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())
    item = SandboxFile(
        'outputs/report.docx',
        b'word',
        'hash',
        'application/octet-stream',
        {'valid': True},
        (SandboxInput('outputs/report.pdf', b'pdf'),),
    )
    with patch.object(tools, '_create_file', AsyncMock(side_effect=[info, preview])) as create:
        assert await tools._store_artifact(item) == 'artifact'
    registrations.assert_called_once_with(('original-key', 'preview-key'))
    assert all(call.args[0] is native_session for call in create.await_args_list)
    assert tools.context.tasks.record_artifact.await_args.args[0] is native_session
    assert tools.context.tasks.record_artifact.await_args.kwargs['preview_file_id'] == preview.id


@pytest.mark.asyncio
async def test_preview_upload_failure_compensates_only_unregistered_original_key() -> None:
    tools = make_tools()
    tools.context.files = SimpleNamespace(
        storage=SimpleNamespace(put=AsyncMock(side_effect=['fresh-key', AppError('storage_error', '上传失败', 503)]))
    )
    tools.context.objects = SimpleNamespace(discard_unregistered=AsyncMock(), registrations=MagicMock())
    item = SandboxFile(
        'outputs/report.docx',
        b'word',
        'hash',
        'application/octet-stream',
        {'valid': True},
        (SandboxInput('outputs/report.pdf', b'pdf'),),
    )
    with pytest.raises(AppError):
        await tools._store_artifact(item)
    tools.context.objects.discard_unregistered.assert_awaited_once_with('fresh-key')
    tools.context.objects.registrations.assert_not_called()


@pytest.mark.asyncio
async def test_empty_formal_output_is_rejected_while_valid_output_is_preserved() -> None:
    tools = make_tools()
    empty = SandboxFile('outputs/empty.txt', b'', EMPTY_SHA256, 'text/plain', {'valid': False})
    valid = SandboxFile('outputs/report.txt', b'valid report', 'hash', 'text/plain', {'valid': True})
    artifact = SimpleNamespace(
        name='report.txt', validation={'valid': True}, model_dump=MagicMock(return_value={'name': 'report.txt'})
    )
    sandbox = SimpleNamespace(collect_outputs=AsyncMock(return_value=(empty, valid)))
    with (
        patch.object(tools, '_sandbox', AsyncMock(return_value=sandbox)),
        patch.object(tools, '_detail', AsyncMock(return_value=SimpleNamespace(artifacts=[]))),
        patch.object(tools, '_store_artifact', AsyncMock(return_value=artifact)) as store,
    ):
        result = await tools._publish()
    store.assert_awaited_once_with(valid)
    assert result['success'] is False and tools.blocking
    assert result['data']['artifacts'] == [{'name': 'report.txt'}]
    assert result['data']['rejected'][0]['path'] == 'outputs/empty.txt'


@pytest.mark.asyncio
async def test_stdout_controls_are_visible_and_checkpoint_binary_bytes_are_unchanged() -> None:
    tools = make_tools()
    binary = b'\x00\xff\x01\r\n\\u0000'
    sandbox = SimpleNamespace(
        execute=AsyncMock(return_value=SandboxCommandResult(0, 'binary\x00output\x01\ud800\n', '')),
        snapshot_files=AsyncMock(return_value=(SandboxInput('working/raw.bin', binary),)),
    )
    tools.session = sandbox
    info = SimpleNamespace(id=uuid4(), sha256=hashlib.sha256(binary).hexdigest())
    with patch.object(tools, '_register', AsyncMock(return_value=info)) as register:
        result = await tools.invoke('run_python', {'code': 'print(chr(0))'}, 'binary-stdout')
    register.assert_awaited_once_with('working/raw.bin', binary, 'work_checkpoint')
    assert result['data']['stdout'] == 'binary\\u0000output\\u0001\\ud800\n'
    assert result.get('text_escaping')
    record = tools.context.tasks.record_step.await_args.kwargs['result']
    assert record['data']['stdout'] == result['data']['stdout']


@pytest.mark.asyncio
async def test_text_write_executes_original_nul_content_and_cached_arguments_remain_equivalent() -> None:
    tools = make_tools()
    content = 'literal\\u0000 and actual\x00'
    binary = content.encode()
    sandbox = SimpleNamespace(
        write_file=AsyncMock(),
        snapshot_files=AsyncMock(return_value=(SandboxInput('working/raw.txt', binary),)),
    )
    tools.session = sandbox
    arguments = {'path': 'working/raw.txt', 'content': content}
    info = SimpleNamespace(id=uuid4(), sha256=hashlib.sha256(binary).hexdigest())
    with patch.object(tools, '_register', AsyncMock(return_value=info)) as register:
        result = await tools.invoke('write_file', arguments, 'nul-content')
    sandbox.write_file.assert_awaited_once_with('working/raw.txt', content)
    register.assert_awaited_once_with('working/raw.txt', binary, 'work_checkpoint')
    record = tools.context.tasks.record_step.await_args.kwargs
    assert '\x00' not in record['details']['arguments']['content']
    assert record['details']['arguments']['content'] != content
    tools.context.tasks.cached_step.return_value = SimpleNamespace(
        kind='tool',
        name='write_file',
        details=record['details'],
        status='succeeded',
        result=record['result'],
    )
    assert await tools.invoke('write_file', arguments, 'nul-content') == result
    sandbox.write_file.assert_awaited_once()


@pytest.mark.asyncio
async def test_literal_unicode_escape_cannot_reuse_execution_of_actual_nul_argument() -> None:
    original = {'path': 'working/raw.txt', 'content': '\x00'}
    literal = {'path': 'working/raw.txt', 'content': '\\u0000'}
    original_details = WorkspaceTools._tool_details(original)
    literal_details = WorkspaceTools._tool_details(literal)
    assert original_details['arguments'] == literal_details['arguments']
    assert original_details['arguments_fingerprint'] != literal_details['arguments_fingerprint']
    cached = SimpleNamespace(
        kind='tool',
        name='write_file',
        details=original_details,
        status='succeeded',
        result={'success': True, 'data': {'path': 'working/raw.txt'}},
    )
    tools = make_tools(cached)
    with pytest.raises(AppError) as error:
        await tools.invoke('write_file', literal, 'same-action')
    assert error.value.code == 'idempotency_conflict'
    tools.context.tasks.record_step.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('order', [('first', 'second'), ('second', 'first')])
async def test_cached_batch_replay_never_rewinds_latest_confirmed_workspace(order: tuple[str, str]) -> None:
    tools = make_tools()
    older = [{'path': 'working/first.txt', 'file_id': str(uuid4()), 'sha256': 'first'}]
    latest = [*older, {'path': 'working/second.txt', 'file_id': str(uuid4()), 'sha256': 'second'}]
    tools.context.tasks.latest_workspace_files.return_value = workspace_state(2, latest)
    arguments = {'path': 'working/first.txt'}
    steps = {
        'first': SimpleNamespace(
            kind='tool',
            name='read_file',
            details=WorkspaceTools._tool_details(arguments),
            status='succeeded',
            result={'success': True, 'data': {'content': 'old'}, '_workspace_files': older, '_workspace_sequence': 1},
        ),
        'second': SimpleNamespace(
            kind='tool',
            name='read_file',
            details=WorkspaceTools._tool_details(arguments),
            status='succeeded',
            result={'success': True, 'data': {'content': 'new'}, '_workspace_files': latest, '_workspace_sequence': 2},
        ),
    }
    tools.context.tasks.cached_step.side_effect = [steps[name] for name in order]
    for name in order:
        result = await tools.invoke('read_file', arguments, name)
        assert tools.workspace_files == latest and tools._workspace_sequence == 2
        assert '_workspace_sequence' not in result and '_workspace_files' not in result
    tools.context.tasks.latest_workspace_files.assert_awaited_once()


@pytest.mark.asyncio
async def test_cached_old_step_cannot_rewind_a_new_mutation_after_restore() -> None:
    tools = make_tools()
    tools.context.tasks.latest_workspace_files.return_value = workspace_state(7, [])
    arguments = {'path': 'working/current.txt', 'content': 'current'}
    sandbox = SimpleNamespace(
        write_file=AsyncMock(),
        snapshot_files=AsyncMock(return_value=(SandboxInput('working/current.txt', b'current'),)),
    )
    tools.session = sandbox
    info = SimpleNamespace(id=uuid4(), sha256=hashlib.sha256(b'current').hexdigest())
    cached_arguments = {'path': 'working/old.txt'}
    cached = SimpleNamespace(
        kind='tool',
        name='read_file',
        details=WorkspaceTools._tool_details(cached_arguments),
        status='succeeded',
        result={
            'success': True,
            'data': {'content': 'old'},
            '_workspace_sequence': 2,
            '_workspace_files': [{'path': 'working/old.txt', 'file_id': str(uuid4()), 'sha256': 'old'}],
        },
    )
    tools.context.tasks.cached_step.side_effect = [None, cached]
    with patch.object(tools, '_register', AsyncMock(return_value=info)):
        await tools.invoke('write_file', arguments, 'new-mutation')
    current = list(tools.workspace_files)
    assert tools._workspace_sequence == 8
    stored = tools.context.tasks.record_step.await_args.kwargs['result']
    assert stored['_workspace_sequence'] == 8
    await tools.invoke('read_file', cached_arguments, 'old-cached-read')
    assert tools.workspace_files == current and tools._workspace_sequence == 8


@pytest.mark.asyncio
async def test_successful_publication_after_repair_clears_only_publication_failure() -> None:
    tools = make_tools()
    empty = SandboxFile('outputs/report.txt', b'', EMPTY_SHA256, 'text/plain', {'valid': False})
    fixed = SandboxFile('outputs/report.txt', b'fixed', 'hash', 'text/plain', {'valid': True})
    artifact = SimpleNamespace(
        name='report.txt', validation={'valid': True}, model_dump=MagicMock(return_value={'name': 'report.txt'})
    )
    sandbox = SimpleNamespace(
        collect_outputs=AsyncMock(side_effect=[(empty,), (fixed,)]),
        write_file=AsyncMock(),
        snapshot_files=AsyncMock(return_value=(SandboxInput('outputs/report.txt', b'fixed'),)),
    )
    tools.session = sandbox
    info = SimpleNamespace(id=uuid4(), sha256=hashlib.sha256(b'fixed').hexdigest())
    with (
        patch.object(tools, '_detail', AsyncMock(return_value=SimpleNamespace(artifacts=[]))),
        patch.object(tools, '_register', AsyncMock(return_value=info)),
        patch.object(tools, '_store_artifact', AsyncMock(return_value=artifact)),
    ):
        failed = await tools.invoke('publish_outputs', {}, 'empty')
        assert failed['success'] is False and tools.blocking
        await tools.invoke('write_file', {'path': fixed.path, 'content': 'fixed'}, 'repair')
        assert tools.blocking
        published = await tools.invoke('publish_outputs', {}, 'fixed')
    assert published['success'] is True and not tools.blocking


@pytest.mark.asyncio
async def test_valid_publication_does_not_hide_an_unresolved_command_failure() -> None:
    tools = make_tools()
    valid = SandboxFile('outputs/report.txt', b'old valid output', 'hash', 'text/plain', {'valid': True})
    artifact = SimpleNamespace(
        name='report.txt', validation={'valid': True}, model_dump=MagicMock(return_value={'name': 'report.txt'})
    )
    tools.session = SimpleNamespace(
        execute=AsyncMock(return_value=SandboxCommandResult(1, '', 'incomplete')),
        collect_outputs=AsyncMock(return_value=(valid,)),
    )
    with (
        patch.object(tools, '_snapshot', AsyncMock()),
        patch.object(tools, '_detail', AsyncMock(return_value=SimpleNamespace(artifacts=[]))),
        patch.object(tools, '_store_artifact', AsyncMock(return_value=artifact)),
    ):
        failed = await tools.invoke('run_python', {'code': 'failed()'}, 'failed-execution')
        assert failed['success'] is False
        published = await tools.invoke('publish_outputs', {}, 'existing-artifact')
    assert published['success'] is True and tools.blocking


@pytest.mark.asyncio
async def test_finalize_restores_latest_outputs_even_without_a_tool_callback() -> None:
    tools = make_tools()
    tools.claim.payload['resume'] = True
    tools.service.guard.return_value = Principal(tools.principal.id, 'owner', True)
    files = [{'path': 'outputs/report.txt', 'file_id': str(uuid4()), 'sha256': 'report'}]
    tools.context.tasks.latest_workspace_files.return_value = workspace_state(9, files)
    with patch.object(tools, '_publish', AsyncMock(return_value={'success': True})) as publish:
        await tools.finalize_outputs()
    publish.assert_awaited_once_with(required=False)
    assert tools.workspace_files == files and tools._workspace_sequence == 9
    tools.context.tasks.latest_workspace_files.assert_awaited_once()


@pytest.mark.asyncio
async def test_finalize_without_outputs_keeps_greeting_free_of_sandbox() -> None:
    tools = make_tools()
    with patch.object(tools, '_publish', AsyncMock()) as publish:
        await tools.finalize_outputs()
    publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_snapshot_rejects_control_characters_in_paths_before_registration() -> None:
    tools = make_tools()
    tools.session = SimpleNamespace(
        snapshot_files=AsyncMock(return_value=(SandboxInput('working/a\x01.txt', b'unchanged'),))
    )
    with patch.object(tools, '_register', AsyncMock()) as register, pytest.raises(AppError) as error:
        await tools._snapshot()
    assert error.value.code == 'sandbox_invalid_path'
    register.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirmed_failed_command_with_side_effects_is_not_reexecuted_on_resume() -> None:
    first = make_tools()
    appended = []

    async def execute(*_args: object, **_kwargs: object) -> SandboxCommandResult:
        appended.append(b'event\n')
        return SandboxCommandResult(1, '', 'failed after append')

    sandbox = SimpleNamespace(
        execute=AsyncMock(side_effect=execute),
        snapshot_files=AsyncMock(side_effect=lambda: (SandboxInput('working/events.txt', b''.join(appended)),)),
    )
    first.session = sandbox
    arguments = {'code': 'append_then_fail()'}
    info = SimpleNamespace(id=uuid4(), sha256=hashlib.sha256(b'event\n').hexdigest())
    with patch.object(first, '_register', AsyncMock(return_value=info)) as register:
        outcome = await first.invoke('run_python', arguments, 'append-once')
    saved = first.context.tasks.record_step.await_args.kwargs
    assert saved['status'] == 'failed' and saved['result']['_workspace_failures'] == ['execution']
    cached = SimpleNamespace(
        kind='tool', name='run_python', details=saved['details'], status='failed', result=saved['result']
    )
    resumed = make_tools(cached)
    resumed.claim.payload['resume'] = True
    resumed.context.tasks.latest_workspace_files.return_value = workspace_state(
        saved['result']['_workspace_sequence'],
        saved['result']['_workspace_files'],
        failed=('execution',),
        run_id=first.claim.id,
    )
    resumed.session = sandbox
    assert await resumed.invoke('run_python', arguments, 'append-once') == outcome
    assert appended == [b'event\n'] and resumed.blocking
    sandbox.execute.assert_awaited_once()
    register.assert_awaited_once()
    resumed.context.tasks.record_step.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('order', [('failure', 'repair'), ('repair', 'failure')])
async def test_old_failed_cache_does_not_reblock_latest_repaired_state(order: tuple[str, str]) -> None:
    tools = make_tools()
    tools.claim.payload['resume'] = True
    tools.context.tasks.latest_workspace_files.return_value = workspace_state(2, [], run_id=tools.claim.id)
    arguments = {'code': 'confirmed()'}
    steps = {
        'failure': SimpleNamespace(
            kind='tool',
            name='run_python',
            details=WorkspaceTools._tool_details(arguments),
            status='failed',
            result={
                'success': False,
                'error': {'code': 'command_failed'},
                '_workspace_files': [],
                '_workspace_sequence': 1,
                '_workspace_failures': ['execution'],
            },
        ),
        'repair': SimpleNamespace(
            kind='tool',
            name='run_python',
            details=WorkspaceTools._tool_details(arguments),
            status='succeeded',
            result={
                'success': True,
                'data': {},
                '_workspace_files': [],
                '_workspace_sequence': 2,
                '_workspace_failures': [],
            },
        ),
    }
    tools.context.tasks.cached_step.side_effect = [steps[name] for name in order]
    with patch.object(tools, '_dispatch', AsyncMock()) as dispatch:
        for name in order:
            await tools.invoke('run_python', arguments, name)
            assert not tools.blocking and tools._workspace_sequence == 2
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('resume', [False, True])
async def test_zero_tool_resume_keeps_unresolved_failures_and_new_turn_clears_them(resume: bool) -> None:
    tools = make_tools()
    tools.claim.payload.update({'resume': resume})
    tools.context.tasks.latest_workspace_files.return_value = workspace_state(5, [], failed=('execution',))
    with patch.object(tools, '_publish', AsyncMock()) as publish:
        await tools.finalize_outputs()
    assert tools.blocking is resume
    publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_finalize_read_only_conversation_does_not_start_sandbox_for_old_outputs() -> None:
    tools = make_tools()
    files = [{'path': 'outputs/report.txt', 'file_id': str(uuid4()), 'sha256': 'report'}]
    tools.context.tasks.latest_workspace_files.return_value = workspace_state(9, files)
    with patch.object(tools, '_publish', AsyncMock()) as publish:
        await tools.finalize_outputs()
    publish.assert_not_awaited()
    tools.service.guard.assert_awaited_once_with(tools.claim)


def test_model_receives_code_output_without_repeating_the_environment_inventory() -> None:
    original = {
        'success': True,
        'data': {
            'exit_code': 0,
            'stdout': 'total=42',
            'stderr': '',
            'environment': ['numpy==2.2.6', 'opencv-python-headless==4.12.0.88'],
        },
        'error': None,
    }
    shown = WorkspaceTools._present(original, 'execution-1')
    assert shown['data'] == {'exit_code': 0, 'stdout': 'total=42', 'stderr': '', 'full_message_id': 'execution-1'}
    assert original['data']['environment'] == ['numpy==2.2.6', 'opencv-python-headless==4.12.0.88']


def test_dependency_timeout_retains_full_audit_but_gives_the_model_a_short_reason() -> None:
    message = ('Traceback: dependency preparation stack\n' * 100) + 'ReadTimeoutError: download timed out'
    original = {'success': False, 'error': {'code': 'sandbox_dependency_failed', 'message': message}}
    shown = WorkspaceTools._present(original, 'dependency-1')
    assert shown['success'] is False and shown['data']['phase'] == 'dependency_preparation'
    assert shown['data']['full_message_id'] == 'dependency-1'
    assert '尚未执行' in shown['error']['message']
    assert len(shown['error']['message']) < 200
    assert original['error']['message'] == message


def test_business_execution_errors_remain_available_to_the_model() -> None:
    original = {
        'success': False,
        'data': {'exit_code': 1, 'stdout': '', 'stderr': 'ValueError: missing amount'},
        'error': {'code': 'command_failed', 'message': '请根据真实执行错误修正后重试'},
    }
    assert WorkspaceTools._present(original, 'business-1') == original


@pytest.mark.asyncio
async def test_first_dependency_failure_returns_compact_result_and_records_original_error() -> None:
    tools = make_tools()
    message = ('preparation traceback\n' * 100) + 'ReadTimeoutError: download timed out'
    with patch.object(tools, '_dispatch', AsyncMock(side_effect=AppError('sandbox_dependency_failed', message, 422))):
        shown = await tools.invoke(
            'run_python', {'code': 'import cv2', 'packages': ['opencv-python-headless']}, 'prepare-1'
        )
    assert shown['success'] is False
    assert shown['data']['phase'] == 'dependency_preparation'
    assert len(shown['error']['message']) < 200
    recorded = tools.context.tasks.record_step.call_args.kwargs['result']
    assert recorded['error']['message'] == message


def test_parallel_read_budget_is_shared_and_source_survives_a_large_preview() -> None:
    tools = make_tools()
    first, second = uuid4(), uuid4()
    calls = tuple(
        ModelToolCall(id=str(i), name='read_sheet', arguments='{"file_id":"' + str(i) + '"}') for i in (first, second)
    )
    tools.progress.tool_result_tokens = 1600
    tools.prepare_reads(calls)
    assert tools._read_share == 800
    for i in (first, second):
        value = tools._shown(
            'read_sheet', {'success': True, 'data': {'rows': ['内容' * 8000]}, 'source': ['file:' + str(i)]}, str(i)
        )
        assert value['source'] == ['file:' + str(i)] and value['data']['full_message_id'] == str(i)
    assert tools.progress.tool_result_tokens > 0
    tools.prepare_reads((calls[0], calls[0].model_copy(update={'id': 'another'})))
    assert tools._read_share is None
    tools.prepare_reads((calls[0], ModelToolCall(id='write', name='write_file')))
    assert tools._read_share is None


@pytest.mark.parametrize('allowance', [1600, 32768])
async def test_wide_sheet_keeps_rows_and_continuation_under_shared_budget(allowance: int) -> None:
    tools = make_tools()
    file_id = uuid4()
    info = SimpleNamespace(id=file_id, original_filename='ledger.csv')
    rows = [[i, *(['x' * 95] * 4)] for i in range(1, 41)]

    def read(*args: object, start_row: int, limit: int, **kwargs: object) -> dict:
        page = rows[start_row - 1 : start_row - 1 + limit]
        return {
            'start_row': start_row,
            'rows': page,
            'next_row': start_row + len(page) if start_row + len(page) <= len(rows) else None,
        }

    tools.context.reader = SimpleNamespace(read_sheet=read)
    seen: list[list[object]] = []
    with patch.object(tools, '_file', AsyncMock(return_value=(info, b'', 'inputs/ledger.csv'))):
        while len(seen) < len(rows):
            tools.progress.tool_result_tokens = allowance * 2
            tools._read_share = allowance
            page = await tools._read_sheet({'file_id': str(file_id), 'start_row': len(seen) + 1})
            shown = tools._shown('read_sheet', page, 'ledger')
            assert shown['source'] == ['file:' + str(file_id)]
            data = shown['data']
            assert isinstance(data, dict) and data['rows'] and 'preview' not in data
            seen.extend(data['rows'])
            assert data['next_row'] == (len(seen) + 1 if len(seen) < len(rows) else None)
            assert tools.progress.tool_result_tokens >= allowance
            if allowance == 32768:
                assert len(seen) == len(rows)
    assert seen == rows
