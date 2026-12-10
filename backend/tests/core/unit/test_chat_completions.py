import json
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from openai.types.responses import Response, ResponseCompletedEvent

from daip.api.common.errors import install_error_handlers
from daip.api.common.middleware import LARGE_INFERENCE_BODY_BYTES, PublicTransportMiddleware
from daip.api.inference import chat, response_api, streaming
from daip.application.execution import public_runs
from daip.modules.models.public import ModelBinding, ModelMessage
from daip.runtime.contracts import RunSnapshot, RunUsage


@pytest.mark.asyncio
async def test_openai_client_token_limit_and_usage_with_reasoning_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    model_id = uuid4()
    owner_id = uuid4()
    run = RunSnapshot(
        id=uuid4(),
        resource_type='public',
        resource_id=uuid4(),
        status='completed',
        attempt_id=None,
        attempt_no=1,
        revision=1,
        projection_seq=1,
        text='您好',
        error=None,
        created_at=datetime.now(timezone.utc),
        usage=RunUsage(input_tokens=5, output_tokens=3, status='known'),
    )

    async def snapshots(*args: object, **kwargs: object) -> AsyncIterator[RunSnapshot]:
        yield run

    admit = AsyncMock(return_value=(run, owner_id, 'test-key'))
    monkeypatch.setattr(chat, 'admit', admit)
    monkeypatch.setattr(streaming, 'snapshots', snapshots)
    monkeypatch.setattr(streaming, 'cancel', AsyncMock())
    app = FastAPI()
    app.state.container = object()
    app.include_router(chat.router)
    install_error_handlers(app)
    request = {
        'model': str(model_id),
        'messages': [{'role': 'user', 'content': '你好'}],
        'temperature': 0.2,
        'store': False,
        'n': 1,
        'metadata': {'client': 'fixture'},
        'service_tier': 'auto',
        'stream': True,
        'stream_options': {'include_usage': True, 'include_obfuscation': False},
        'max_completion_tokens': 32,
        'thinking': {'type': 'disabled'},
        'enable_thinking': False,
        'reasoning_effort': 'none',
        'reasoning': {'effort': 'none'},
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/v1/chat/completions', json=request)
        assert response.status_code == HTTPStatus.OK, response.text
        assert admit.await_args.args[-1] == {
            'temperature': 0.2,
            'max_tokens': 32,
            'reasoning_effort': 'none',
            'thinking_enabled': False,
        }
        data = [line[6:] for line in response.text.splitlines() if line.startswith('data: ')]
        assert data[-1] == '[DONE]'
        chunks = [json.loads(line) for line in data[:-1]]
        assert any(chunk['choices'][0]['delta'] == {'content': '您好'} for chunk in chunks[:-1])
        assert all(chunk['usage'] is None for chunk in chunks[:-1])
        assert chunks[-1]['choices'] == []
        assert chunks[-1]['usage'] == {'prompt_tokens': 5, 'completion_tokens': 3, 'total_tokens': 8}

        for bad in ({'max_tokens': 16}, {'enable_thinking': True}, {'stream': False}, {'tool_choice': 'required'}):
            invalid = await client.post('/v1/chat/completions', json={**request, **bad})
            assert invalid.status_code == HTTPStatus.BAD_REQUEST
        for store in (True, 0, 'false'):
            invalid = await client.post('/v1/chat/completions', json={**request, 'store': store})
            assert invalid.status_code == HTTPStatus.BAD_REQUEST
            assert invalid.json()['error']['param'] == 'store'
        assert admit.await_count == 1


@pytest.mark.parametrize('stream', [False, True])
async def test_public_tool_image_and_json_round_trip(monkeypatch: pytest.MonkeyPatch, stream: bool) -> None:
    call = {'id': 'call-1', 'type': 'function', 'function': {'name': 'get_status', 'arguments': '{}'}}
    run = RunSnapshot(
        id=uuid4(),
        resource_type='public',
        resource_id=uuid4(),
        status='completed',
        attempt_id=None,
        attempt_no=1,
        revision=1,
        projection_seq=1,
        text='',
        error=None,
        created_at=datetime.now(timezone.utc),
        result={'tool_calls': [{'id': 'call-1', 'name': 'get_status', 'arguments': '{}'}]},
    )

    async def snapshots(*args: object, **kwargs: object) -> AsyncIterator[RunSnapshot]:
        if stream:
            yield run.model_copy(
                update={
                    'status': 'running',
                    'result': {
                        'tool_progress_json': json.dumps(
                            [
                                {'id': 'call-1', 'name': 'get_status', 'arguments': '{'},
                            ]
                        )
                    },
                }
            )
        yield run

    admit = AsyncMock(return_value=(run, uuid4(), 'test-key'))
    monkeypatch.setattr(chat, 'admit', admit)
    monkeypatch.setattr(streaming, 'snapshots', snapshots)
    monkeypatch.setattr(streaming, 'cancel', AsyncMock())
    app = FastAPI()
    app.state.container = object()
    app.include_router(chat.router)
    install_error_handlers(app)
    request = {
        'model': str(uuid4()),
        'stream': stream,
        'response_format': {'type': 'json_object'},
        'thinking_budget': 128,
        'enable_thinking': True,
        'tool_choice': 'auto',
        'tools': [{'type': 'function', 'function': {'name': 'get_status', 'parameters': {'type': 'object'}}}],
        'messages': [
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': 'Inspect the image'},
                    {'type': 'image_url', 'image_url': {'url': 'https://example.com/status.png', 'detail': 'low'}},
                ],
            },
            {'role': 'assistant', 'content': None, 'tool_calls': [call]},
            {'role': 'tool', 'content': '{}', 'tool_call_id': 'call-1'},
        ],
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/v1/chat/completions', json=request)
    assert response.status_code == HTTPStatus.OK, response.text
    sent = admit.await_args.kwargs['agent_messages']
    assert sent[0].image_count == 1
    assert sent[0].content == 'Inspect the image'
    assert sent[1].tool_calls[0].id == sent[2].tool_call_id == 'call-1'
    assert admit.await_args.kwargs['tools'] == tuple(request['tools'])
    assert admit.await_args.args[-1] == {
        'thinking_budget': 128,
        'tool_choice': 'auto',
        'response_format': 'json_object',
        'thinking_enabled': True,
    }
    if stream:
        data = [line[6:] for line in response.text.splitlines() if line.startswith('data: ')]
        choices = [json.loads(item)['choices'][0] for item in data[:-1]]
        assert data[-1] == '[DONE]'
        deltas = [choice['delta']['tool_calls'][0] for choice in choices if 'tool_calls' in choice['delta']]
        assert deltas[0] == {'index': 0, **call, 'function': {'name': 'get_status', 'arguments': ''}}
        assert deltas[1:] == [
            {'index': 0, 'function': {'arguments': '{'}},
            {'index': 0, 'function': {'arguments': '}'}},
        ]
        assert choices[-1]['finish_reason'] == 'tool_calls'
    else:
        choice = response.json()['choices'][0]
        assert choice['finish_reason'] == 'tool_calls'
        assert choice['message'] == {'role': 'assistant', 'content': None, 'tool_calls': [call]}


@pytest.mark.parametrize(('requested_limit', 'expected_limit'), [(None, 100), (32, 32), (100, 100), (128, 100)])
async def test_public_admission_caps_requested_output_to_model_limit(
    monkeypatch: pytest.MonkeyPatch,
    requested_limit: int | None,
    expected_limit: int,
) -> None:
    model_id = uuid4()
    identity = SimpleNamespace(owner_id=uuid4(), key_id=uuid4(), application_id=uuid4())
    binding = ModelBinding(
        model_id=model_id,
        connection_id=uuid4(),
        upstream_model='fixture',
        max_output_tokens=100,
    )
    keys = SimpleNamespace(
        authenticate=AsyncMock(return_value=identity),
        authorize_identity=AsyncMock(),
        info_for_identity=AsyncMock(return_value=SimpleNamespace(model_ids=[model_id])),
    )
    models = SimpleNamespace(bindings=SimpleNamespace(resolve=AsyncMock(return_value=binding)))
    admission = SimpleNamespace(reserve=AsyncMock())
    monkeypatch.setattr(public_runs, 'lock_billing_admission', AsyncMock())
    service = public_runs.PublicRunService(keys, models, AsyncMock(), AsyncMock(), admission=admission)
    await service.admit(
        object(),
        'fixture-key',
        model_id=model_id,
        operation='chat',
        messages=(ModelMessage('user', 'Hello'),),
        options={'max_tokens': requested_limit} if requested_limit is not None else {},
    )
    effective = admission.reserve.await_args.kwargs['request'].binding
    assert effective.output_limit_tokens == expected_limit
    assert effective.output_reservation_tokens == expected_limit


@pytest.mark.parametrize('stream', [False, True])
async def test_responses_sdk_shape_and_function_output_round_trip(
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
) -> None:
    model = uuid4()
    run = RunSnapshot(
        id=uuid4(),
        resource_type='public',
        resource_id=uuid4(),
        status='completed',
        attempt_id=None,
        attempt_no=1,
        revision=1,
        projection_seq=1,
        text='完成',
        error=None,
        created_at=datetime.now(timezone.utc),
        usage=RunUsage(input_tokens=20, output_tokens=8, status='known'),
        result={
            'tool_calls': [{'id': 'call-2', 'name': 'get_status', 'arguments': '{}'}],
            'usage_details': {'cached_tokens': 4, 'reasoning_tokens': 2},
        },
    )

    async def snapshots(*args: object, **kwargs: object) -> AsyncIterator[RunSnapshot]:
        yield run

    admit = AsyncMock(return_value=(run, uuid4(), 'test-key'))
    monkeypatch.setattr(chat, 'admit', admit)
    monkeypatch.setattr(streaming, 'snapshots', snapshots)
    monkeypatch.setattr(response_api, 'snapshots', snapshots)
    monkeypatch.setattr(response_api, 'cancel', AsyncMock())
    app = FastAPI()
    app.state.container = object()
    app.include_router(response_api.router)
    install_error_handlers(app)
    schema = {'type': 'object', 'properties': {'status': {'type': 'string'}}}
    request = {
        'model': str(model),
        'stream': stream,
        'store': False,
        'instructions': 'Use the tool if needed.',
        'input': [
            {'role': 'user', 'content': [{'type': 'input_text', 'text': 'get status'}]},
            {'type': 'function_call', 'name': 'get_status', 'call_id': 'call-1', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': 'call-1', 'output': '{"status":"ok"}'},
        ],
        'tools': [{'type': 'function', 'name': 'get_status', 'parameters': {'type': 'object'}}],
        'text': {'format': {'type': 'json_schema', 'name': 'status', 'schema': schema}},
        'metadata': {'client': 'fixture'},
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/v1/responses', json=request)
    assert response.status_code == HTTPStatus.OK, response.text
    assert admit.await_args.kwargs['agent_messages'][-1].tool_call_id == 'call-1'
    assert admit.await_args.args[-1]['response_format'] == {
        'type': 'json_schema',
        'json_schema': {'name': 'status', 'schema': schema},
    }
    if stream:
        frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        assert [event['sequence_number'] for event in frames] == list(range(len(frames)))
        assert any(event['type'] == 'response.function_call_arguments.delta' for event in frames)
        result = ResponseCompletedEvent.model_validate(frames[-1]).response
    else:
        result = Response.model_validate(response.json())
    assert result.output_text == '完成'
    assert result.output[-1].type == 'function_call'
    assert result.metadata == {'client': 'fixture'}
    assert result.usage is not None
    assert result.usage.model_dump(include={'input_tokens_details', 'output_tokens_details'}, exclude_none=True) == {
        'input_tokens_details': {'cached_tokens': 4, 'cache_write_tokens': 0},
        'output_tokens_details': {'reasoning_tokens': 2},
    }


async def test_media_transport_limit_only_expands_generation_routes() -> None:
    app = FastAPI()
    app.add_middleware(PublicTransportMiddleware)

    @app.post('/v1/chat/completions')
    @app.post('/v1/responses')
    @app.post('/v1/embeddings')
    async def accepted() -> dict[str, bool]:
        return {'accepted': True}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        for path in ('/v1/chat/completions', '/v1/responses'):
            body = b' ' * (1024 * 1024 + 1)
            result = await client.post(path, content=body, headers={'Content-Type': 'application/json'})
            assert result.status_code == HTTPStatus.OK
            too_large = await client.post(
                path,
                content=b'',
                headers={'Content-Type': 'application/json', 'Content-Length': str(LARGE_INFERENCE_BODY_BYTES + 1)},
            )
            assert too_large.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        still_limited = await client.post('/v1/embeddings', content=body, headers={'Content-Type': 'application/json'})
        assert still_limited.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
