"""Inference waiting, disconnect handling and SSE encoding over native runs."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import suppress
from secrets import token_hex
from time import monotonic
from typing import cast
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.types import Receive, Scope, Send

from daip.api.common.run_polling import RunPollInterval
from daip.api.inference.errors import error_payload
from daip.api.inference.responses import AgentOutputFile
from daip.api.inference.schemas import ChatStreamOptions
from daip.application.execution.timeouts import MODEL_TIMEOUT_CODES
from daip.bootstrap.container import Container
from daip.modules.agents.public import AgentStreamOptions
from daip.modules.developer.public import Scope as KeyScope
from daip.modules.models.public import PROVIDER_BILLING_CODES, ModelToolCall
from daip.runtime.contracts import TERMINAL_STATUSES, RunSnapshot
from daip.shared.errors import AppError
from daip.shared.principal import Principal


class AgentClientDisconnected(AppError):
    """End an abandoned HTTP request without flagging a failed agent execution."""

    def __init__(self) -> None:
        super().__init__('client_disconnected', '客户端已断开连接', 499)


async def cancel(container: Container, run_id: UUID, owner_id: UUID, *, disconnected: bool = False) -> None:
    async with container.database.sessions.begin() as session:
        await container.public_runs.cancel(session, run_id, owner_id, disconnected=disconnected)


async def snapshots(
    container: Container, request: Request, run_id: UUID, owner_id: UUID, token: str, *, scope: KeyScope
) -> AsyncIterator[RunSnapshot]:
    terminal = False
    disconnected = False
    interval = RunPollInterval(0.05)
    deadline = monotonic() + container.settings.provider_total_timeout_seconds + 60
    try:
        while True:
            async with container.database.sessions() as session:
                identity = await container.keys.authenticate(session, token, scope=scope)
                snapshot = await container.runs.snapshot(session, run_id, owner_id)
                if scope == 'agents:invoke' and snapshot.revision != interval.revision:
                    if snapshot.resource_type != 'agent_invocation':
                        raise AppError('run_not_found', 'Run is unavailable', 404)
                    await container.agents.require_enabled_application(
                        session, Principal(identity.owner_id, '', False), snapshot.resource_id, identity.application_id
                    )
                    await container.keys.authorize_run(
                        session, run_id, scope=scope, agent_id=snapshot.resource_id, expected_identity=identity
                    )
                    await container.knowledge_preparation.require_run_bases(session, run_id, snapshot.resource_id)
            terminal = snapshot.status in TERMINAL_STATUSES
            changed = snapshot.revision != interval.revision
            delay = interval.next_delay(snapshot)
            if changed or terminal:
                yield snapshot
            if terminal:
                return
            if monotonic() > deadline:
                raise AppError('request_wait_timeout', '等待运行结果超过时限，请查询原运行状态', 504)
            if await request.is_disconnected():
                if scope == 'agents:invoke':
                    raise AgentClientDisconnected
                raise asyncio.CancelledError
            await asyncio.sleep(min(delay, max(0, deadline - monotonic())))
    except (AgentClientDisconnected, asyncio.CancelledError, GeneratorExit):
        disconnected = True
        raise
    finally:
        # Authorization failures and timeouts still cancel. A disconnected observer
        # can retrieve its registered files when the original agent finishes.
        if not terminal:
            cleanup = asyncio.create_task(cancel(container, run_id, owner_id, disconnected=disconnected))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise


def known_usage(run: RunSnapshot) -> dict[str, object]:
    left, right = run.usage.input_tokens, run.usage.output_tokens
    return {
        'prompt_tokens': left,
        'completion_tokens': right,
        'total_tokens': left + right if left is not None and right is not None else None,
        **usage_details(run),
    }


def usage_details(run: RunSnapshot) -> dict[str, object]:
    details = (run.result or {}).get('usage_details')
    if not isinstance(details, dict):
        return {}
    return {
        group: {field: value}
        for group, field in (
            ('prompt_tokens_details', 'cached_tokens'),
            ('completion_tokens_details', 'reasoning_tokens'),
        )
        if type(value := details.get(field)) is int
    }


def agent_tool_result(run: RunSnapshot) -> dict[str, object]:
    if run.resource_type != 'agent_invocation' or not run.result:
        return {}
    fields: dict[str, object] = {}
    if status := run.result.get('skill_execution'):
        fields['skill_execution'] = status
    outputs = run.result.get('output_files')
    if run.status == 'completed' and isinstance(outputs, list) and outputs:
        fields['output_files'] = [AgentOutputFile.model_validate(item).model_dump(mode='json') for item in outputs]
    return fields


def response_usage(run: RunSnapshot) -> dict[str, object] | None:
    if run.usage.input_tokens is None or run.usage.output_tokens is None:
        return None
    usage = known_usage(run)
    return {
        'input_tokens': usage['prompt_tokens'],
        'output_tokens': usage['completion_tokens'],
        'total_tokens': usage['total_tokens'],
        'input_tokens_details': {
            'cached_tokens': 0,
            'cache_write_tokens': 0,
            **cast('dict[str, object]', usage.get('prompt_tokens_details', {})),
        },
        'output_tokens_details': {
            'reasoning_tokens': 0,
            **cast('dict[str, object]', usage.get('completion_tokens_details', {})),
        },
    }


async def wait_result(
    container: Container, request: Request, run: RunSnapshot, owner_id: UUID, token: str, *, scope: KeyScope
) -> RunSnapshot:
    async for snapshot in snapshots(container, request, run.id, owner_id, token, scope=scope):
        if snapshot.status in TERMINAL_STATUSES:
            if snapshot.status != 'completed':
                raise terminal_error(snapshot)
            return snapshot
    raise AppError('provider_unavailable', 'Model request did not complete', 502)


def terminal_error(snapshot: RunSnapshot) -> AppError:
    if snapshot.resource_type == 'agent_invocation' and snapshot.status == 'cancelled':
        return AppError('agent_request_cancelled', '智能体回合已取消', 409)
    if snapshot.error and snapshot.error.code in MODEL_TIMEOUT_CODES:
        return AppError(snapshot.error.code, snapshot.error.message, 504)
    if snapshot.error and snapshot.error.code in {'rate_limit_exceeded', 'provider_rate_limited'}:
        return AppError(snapshot.error.code, snapshot.error.message, 429)
    if snapshot.error and snapshot.error.code == 'provider_invalid_request':
        return AppError(snapshot.error.code, snapshot.error.message, 400)
    if snapshot.error and snapshot.error.code == 'provider_rejected':
        return AppError(snapshot.error.code, 'Upstream model connection rejected the request', 502)
    if snapshot.error and snapshot.error.code in PROVIDER_BILLING_CODES:
        return AppError(snapshot.error.code, snapshot.error.message, 502)
    return AppError('provider_unavailable', 'Model request did not complete', 502)


def frame(value: dict[str, object] | str, *, event: str | None = None) -> str:
    return (
        (f'event: {event}\n' if event else '')
        + 'data: '
        + (json.dumps(value, ensure_ascii=False, separators=(',', ':')) if isinstance(value, dict) else value)
        + '\n\n'
    )


class LifecycleStream(StreamingResponse):
    def __init__(self, content: AsyncIterator[str], cleanup: Callable[[], Coroutine[object, object, None]]) -> None:
        super().__init__(
            content, media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'}
        )
        self.cleanup = cleanup

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            task = asyncio.create_task(self.cleanup())
            with suppress(asyncio.CancelledError):
                await asyncio.shield(task)
            await task


def wire_tool_calls(run: RunSnapshot) -> list[dict[str, object]]:
    stored = (run.result or {}).get('tool_calls')
    if run.resource_type != 'public':
        return []
    if not isinstance(stored, list) and run.status not in TERMINAL_STATUSES:
        partial = (run.result or {}).get('tool_progress_json')
        if isinstance(partial, str):
            stored = json.loads(partial)
    if not isinstance(stored, list):
        return []
    result: list[dict[str, object]] = []
    for value in stored:
        call = ModelToolCall.model_validate(value)
        result.append(
            {
                'id': call.id,
                'type': 'function',
                'function': {'name': call.name, 'arguments': call.arguments},
            }
        )
    return result


def wire_logprobs(run: RunSnapshot) -> dict[str, object] | None:
    value = (run.result or {}).get('logprobs_json')
    if run.resource_type != 'public' or not isinstance(value, str):
        return None
    try:
        result = json.loads(value)
    except ValueError:
        return None
    return result if isinstance(result, dict) else None


def tool_call_deltas(
    calls: list[dict[str, object]],
    sent: list[dict[str, object]],
) -> list[dict[str, object]]:
    deltas: list[dict[str, object]] = []
    for index, call in enumerate(calls):
        function = call['function']
        assert isinstance(function, dict)
        arguments = function['arguments']
        assert isinstance(arguments, str)
        previous_arguments = ''
        if index < len(sent):
            previous = sent[index]
            previous_function = previous['function']
            assert isinstance(previous_function, dict)
            previous_arguments = previous_function['arguments']
            if (
                previous['id'] != call['id']
                or previous_function['name'] != function['name']
                or not arguments.startswith(previous_arguments)
            ):
                raise AppError('provider_unavailable', 'Model returned inconsistent tool fragments', 502)
        else:
            deltas.append(
                {
                    'index': index,
                    'id': call['id'],
                    'type': 'function',
                    'function': {'name': function['name'], 'arguments': ''},
                }
            )
        deltas.extend(
            {'index': index, 'function': {'arguments': arguments[start : start + 1024]}}
            for start in range(len(previous_arguments), len(arguments), 1024)
        )
    return deltas


def _generation_progress(snapshot: RunSnapshot) -> dict[str, object]:
    progress: dict[str, object] = {'phase': 'generation', 'status': snapshot.status}
    if stage := (snapshot.result or {}).get('skill_execution'):
        progress['skill_execution'] = stage
    return progress


async def chat_frames(  # noqa: PLR0912 - stream text, tool deltas, usage and terminal errors in order.
    container: Container,
    request: Request,
    run: RunSnapshot,
    owner_id: UUID,
    token: str,
    model: UUID,
    *,
    scope: KeyScope,
    conversation_id: UUID | None = None,
    stream_options: AgentStreamOptions | ChatStreamOptions | None = None,
) -> AsyncIterator[str]:
    def chunk(delta: dict[str, object], finish: str | None = None) -> dict[str, object]:
        return {
            'id': 'chatcmpl-' + run.id.hex,
            'object': 'chat.completion.chunk',
            'created': int(run.created_at.timestamp()),
            'model': str(model),
            **({'conversation_id': str(conversation_id)} if conversation_id else {}),
            'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}],
            **(
                {'usage': None}
                if isinstance(stream_options, ChatStreamOptions) and stream_options.include_usage
                else {}
            ),
        }

    def chunk_frame(value: dict[str, object]) -> str:
        if isinstance(stream_options, ChatStreamOptions) and stream_options.include_obfuscation:
            size = len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
            padding = 256 - (size % 256)
            value = {**value, 'obfuscation': token_hex((padding + 1) // 2)[:padding]}
        return frame(value)

    yield chunk_frame(chunk({'role': 'assistant'}))
    sent = ''
    sent_reasoning = ''
    sent_calls: list[dict[str, object]] = []
    last_progress = None
    try:
        async for snapshot in snapshots(container, request, run.id, owner_id, token, scope=scope):
            if isinstance(stream_options, AgentStreamOptions) and stream_options.include_progress:
                progress = _generation_progress(snapshot)
                if progress != last_progress:
                    yield frame(progress, event='progress')
                    last_progress = progress
            if snapshot.reasoning != sent_reasoning:
                if not snapshot.reasoning.startswith(sent_reasoning):
                    raise AppError('provider_unavailable', 'Model request did not complete', 502)
                yield chunk_frame(chunk({'reasoning_content': snapshot.reasoning[len(sent_reasoning) :]}))
                sent_reasoning = snapshot.reasoning
            if snapshot.text != sent:
                if not snapshot.text.startswith(sent):
                    raise AppError('provider_unavailable', 'Model request did not complete', 502)
                yield chunk_frame(chunk({'content': snapshot.text[len(sent) :]}))
                sent = snapshot.text
            calls = wire_tool_calls(snapshot)
            if snapshot.status == 'completed' and len(calls) < len(sent_calls):
                raise AppError('provider_unavailable', 'Model returned incomplete tool fragments', 502)
            for delta in tool_call_deltas(calls, sent_calls):
                yield chunk_frame(chunk({'tool_calls': [delta]}))
            if len(calls) >= len(sent_calls):
                sent_calls = calls
            if snapshot.status == 'completed':
                final = {
                    **chunk({}, 'tool_calls' if calls else snapshot.finish_reason or 'stop'),
                    **agent_tool_result(snapshot),
                }
                if (logprobs := wire_logprobs(snapshot)) is not None:
                    choices = final['choices']
                    assert isinstance(choices, list)
                    choices[0]['logprobs'] = logprobs
                yield chunk_frame(final)
                if stream_options and stream_options.include_usage:
                    yield chunk_frame({**chunk({}), 'choices': [], 'usage': known_usage(snapshot)})
                yield frame('[DONE]')
            elif snapshot.status in TERMINAL_STATUSES:
                error = terminal_error(snapshot)
                yield frame(error_payload(error.code, error.message, error.status_code))
    except AgentClientDisconnected:
        return
    except AppError as error:
        yield frame(error_payload(error.code, error.message, error.status_code))


async def chat_response(
    container: Container,
    request: Request,
    run: RunSnapshot,
    owner_id: UUID,
    token: str,
    model: UUID,
    *,
    stream: bool,
    scope: KeyScope,
    conversation_id: UUID | None = None,
    stream_options: AgentStreamOptions | ChatStreamOptions | None = None,
) -> JSONResponse | StreamingResponse:
    if stream:
        return LifecycleStream(
            chat_frames(
                container,
                request,
                run,
                owner_id,
                token,
                model,
                scope=scope,
                conversation_id=conversation_id,
                stream_options=stream_options,
            ),
            lambda: cancel(container, run.id, owner_id, disconnected=True),
        )
    result = await wait_result(container, request, run, owner_id, token, scope=scope)
    calls = wire_tool_calls(result)
    return JSONResponse(
        {
            'id': 'chatcmpl-' + run.id.hex,
            'object': 'chat.completion',
            'created': int(run.created_at.timestamp()),
            'model': str(model),
            **({'conversation_id': str(conversation_id)} if conversation_id else {}),
            'choices': [
                {
                    'index': 0,
                    'message': {
                        'role': 'assistant',
                        'content': result.text or (None if calls else ''),
                        **({'tool_calls': calls} if calls else {}),
                        **({'reasoning_content': result.reasoning} if result.reasoning else {}),
                    },
                    'finish_reason': 'tool_calls' if calls else result.finish_reason or 'stop',
                    **({'logprobs': logprobs} if (logprobs := wire_logprobs(result)) is not None else {}),
                }
            ],
            'usage': known_usage(result),
            **agent_tool_result(result),
        }
    )
