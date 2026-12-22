import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain.agents.middleware import TodoListMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from daip.infrastructure.agents.adapters.workspace import (
    _ExecutionContext,
    _ExecutionMiddleware,
    _recover_toolsets,
    _tools,
    _wire,
)
from daip.modules.models.public import estimate_tool_schemas
from daip.modules.work.public import WORK_TOOLSETS
from daip.shared.errors import AppError
from tests.unit.test_workspace_tools import make_tools


def selection(code: bool = True) -> _ExecutionMiddleware:
    context = _ExecutionContext(AsyncMock(), {}, execution_instructions='EXECUTION_ONLY_INSTRUCTIONS')
    registry = _tools(context, code, True)
    context.available_tools = (*registry, *TodoListMiddleware().tools)
    return _ExecutionMiddleware(context)


def test_initial_tool_schemas_are_smaller_and_groups_expose_only_their_own_actions() -> None:
    middleware = selection()
    initial = middleware.select_tools({})
    assert {tool.name for tool in initial} == {
        'get_current_time',
        'draft_work_schedule',
        'list_inputs',
        'read_document',
        'read_sheet',
        'load_skill',
        'ask_user',
        'request_input',
        'write_todos',
        'web_search',
        'load_tools',
    }
    initial_tokens = estimate_tool_schemas(middleware.context.schemas)
    python = middleware.select_tools({'loaded_toolsets': {'python': True}})
    assert 'run_python' in {tool.name for tool in python} and 'execute' not in {tool.name for tool in python}
    assert 'EXECUTION_ONLY_INSTRUCTIONS' not in middleware._system({})
    assert 'EXECUTION_ONLY_INSTRUCTIONS' in middleware._system({'loaded_toolsets': {'python': True}})
    middleware.select_tools({'loaded_toolsets': dict.fromkeys(WORK_TOOLSETS, True)})
    assert initial_tokens < estimate_tool_schemas(middleware.context.schemas)


def test_shell_tool_schema_accepts_packages_for_python_scripts() -> None:
    visible = selection().select_tools({'loaded_toolsets': {'shell': True}})
    execute = next(tool for tool in visible if tool.name == 'execute')
    arguments = execute.args_schema.model_validate({'command': 'python script.py', 'packages': ['cryptography']})
    assert arguments.model_dump()['packages'] == ['cryptography']


def test_code_groups_are_not_exposed_by_schema_or_stale_checkpoint_flags_without_permission() -> None:
    middleware = selection(False)
    visible = middleware.select_tools({'loaded_toolsets': dict.fromkeys(WORK_TOOLSETS, True)})
    assert not {'run_python', 'execute', 'write_file', 'publish_outputs'}.intersection(tool.name for tool in visible)
    loader = next(tool for tool in visible if tool.name == 'load_tools')
    schema = json.dumps(loader.args_schema.model_json_schema())
    assert 'inspection' in schema and 'python' not in schema and 'shell' not in schema


def test_checkpoint_repairs_reset_group_flags_using_successful_loader_results() -> None:
    successful = {'success': True, 'data': {'loaded_toolsets': ['python']}}
    unrelated = {'success': True, 'data': {'loaded_toolsets': ['shell']}}
    recovered = _recover_toolsets(
        [
            ToolMessage(json.dumps(successful), name='load_tools', tool_call_id='load-python'),
            ToolMessage(json.dumps(unrelated), name='read_document', tool_call_id='read'),
            ToolMessage(json.dumps(unrelated), name='load_tools', tool_call_id='failed-load', status='error'),
            HumanMessage(json.dumps(unrelated)),
        ]
    )
    assert recovered == {'python'}
    for code_enabled in (True, False):
        middleware = selection(code_enabled)
        middleware.context.recovered_toolsets = recovered
        visible = middleware.select_tools({'loaded_toolsets': dict.fromkeys(WORK_TOOLSETS, False)})
        assert ('run_python' in {tool.name for tool in visible}) is code_enabled
        assert 'execute' not in {tool.name for tool in visible}


async def test_unloaded_tool_call_is_rejected_before_the_business_handler_runs() -> None:
    middleware = selection()
    request = SimpleNamespace(
        tool_call={'id': 'unexpected-python', 'name': 'run_python', 'args': {'code': 'print(1)'}},
        state={'messages': [AIMessage(id='model-1', content='')], 'toolsets_revision': 1},
    )
    handler = AsyncMock()
    result = await middleware.awrap_tool_call(request, handler)
    handler.assert_not_awaited()
    assert result.status == 'error' and json.loads(result.content)['error']['code'] == 'work_tool_not_loaded'


async def test_cached_code_group_loading_rechecks_current_permission_before_reusing_result() -> None:
    arguments = {'groups': ['python']}
    cached = SimpleNamespace(
        kind='tool',
        name='load_tools',
        status='succeeded',
        details=make_tools()._tool_details(arguments),
        result={'success': True, 'data': {'loaded_toolsets': ['python']}},
    )
    tools = make_tools(cached)

    async def guard(*args: object, code: bool = False) -> object:
        if code:
            raise AppError('forbidden', '执行权限已撤回', 403)
        return tools.principal

    tools.service.guard = AsyncMock(side_effect=guard)
    with pytest.raises(AppError, match='执行权限已撤回'):
        await tools.invoke('load_tools', arguments, 'cached-load')
    tools.context.tasks.cached_step.assert_not_awaited()
    assert tools.session is None


async def test_current_time_uses_workspace_clock_without_code_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('daip.application.work.tools.utcnow', lambda: datetime(2026, 12, 13, 17, 2, 3, tzinfo=UTC))
    clock = next(tool for tool in selection(False).select_tools({}) if tool.name == 'get_current_time')
    arguments = clock.args_schema.model_validate({}).model_dump()
    tools = make_tools()

    result = await tools.invoke(clock.name, arguments, 'check-time')

    assert result['data'] == {'current_datetime': '2026-12-14T01:02:03+08:00', 'timezone': 'Asia/Shanghai'}
    tools.service.guard.assert_awaited_once_with(tools.claim, code=False)
    assert tools.session is None
    assert tools.context.tasks.record_step.await_args.kwargs['status'] == 'succeeded'


async def test_loading_records_a_real_step_without_starting_a_sandbox() -> None:
    tools = make_tools()
    result = await tools.invoke('load_tools', {'groups': ['python', 'inspection']}, 'load')
    assert result['data']['loaded_toolsets'] == ['inspection', 'python']
    assert 'run_python' in result['data']['tools'] and 'execute' not in result['data']['tools']
    assert tools.session is None and tools.progress.tool_calls == 1
    assert tools.context.tasks.record_step.await_args.kwargs['status'] == 'succeeded'
    tools.service.guard.assert_any_await(tools.claim, code=True)


@pytest.mark.parametrize('groups', [[], ['unknown'], ['python', {}], 'python'])
async def test_invalid_group_requests_do_not_enable_any_tools(groups: object) -> None:
    tools = make_tools()
    with pytest.raises(AppError) as error:
        await tools.invoke('load_tools', {'groups': groups}, 'invalid-group')
    assert error.value.code == 'invalid_work_toolset' and tools.session is None


def test_legacy_skill_message_omits_duplicated_content_and_preserves_script_paths() -> None:
    middleware = selection()
    middleware.context.skill_texts = {'alpha': '报表操作步骤', 'alias': '报表操作步骤'}
    prompt = middleware._system({'loaded_skills': ['alpha', 'alias']})
    legacy = ToolMessage(
        name='load_skill',
        tool_call_id='load',
        content=json.dumps(
            {
                'success': True,
                'data': {'name': 'alpha', 'instructions': '报表操作步骤', 'files': [{'path': 'scripts/report.py'}]},
            },
            ensure_ascii=False,
        ),
    )
    assert prompt.count('报表操作步骤') == 1
    assert 'instructions' not in _wire(legacy).content
    assert 'scripts/report.py' in _wire(legacy).content
    assert '报表操作步骤' in legacy.content


async def test_combined_skill_loading_checks_permissions_before_the_handler() -> None:
    loader = next(tool for tool in selection(False).select_tools({}) if tool.name == 'load_skill')
    with pytest.raises(ValueError):
        loader.args_schema.model_validate({'name': 'lookup', 'groups': ['shell']})
    tools = make_tools()
    tools.service.guard = AsyncMock(side_effect=AppError('forbidden', '执行权限已撤回', 403))
    with pytest.raises(AppError, match='执行权限已撤回'):
        await tools.invoke('load_skill', {'name': 'lookup', 'groups': ['shell']}, 'combined')
    tools.service.guard.assert_awaited_once_with(tools.claim, code=True)
    tools.context.tasks.cached_step.assert_not_awaited()
