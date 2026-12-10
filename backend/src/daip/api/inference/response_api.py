"""OpenAI Responses protocol over DAIP's native public execution and billing."""

from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from daip.api.common.dependencies import ContainerDependency
from daip.api.inference.chat import admit_chat
from daip.api.inference.schemas import ChatBody, ClientMetadata
from daip.api.inference.streaming import (
    LifecycleStream,
    cancel,
    frame,
    response_usage,
    snapshots,
    terminal_error,
    wait_result,
    wire_tool_calls,
)
from daip.runtime.contracts import TERMINAL_STATUSES, RunSnapshot
from daip.shared.errors import AppError
from daip.shared.numbers import MAX_SAFE_INTEGER

router = APIRouter(prefix='/v1', tags=['inference'], dependencies=[Depends(HTTPBearer(auto_error=False))])


class ResponseBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model: UUID = Field(description='当前密钥已授权的模型 ID。')
    input: str | list[dict[str, Any]] = Field(
        min_length=1, max_length=64000, description='文本，或含消息、函数调用与工具结果的输入列表。'
    )
    instructions: str | None = Field(default=None, max_length=64000)
    stream: bool = Field(default=False, strict=True)
    store: bool | None = Field(default=False, strict=True)
    background: bool | None = Field(default=False, strict=True)
    metadata: ClientMetadata | None = None
    max_output_tokens: int | None = Field(default=None, strict=True, gt=0, le=MAX_SAFE_INTEGER)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    tools: list[dict[str, Any]] = Field(default_factory=list, max_length=128)
    tool_choice: Literal['auto', 'none', 'required'] | dict[str, Any] | None = None
    parallel_tool_calls: bool | None = Field(default=None, strict=True)
    reasoning: dict[str, Any] | None = None
    text: dict[str, Any] | None = None
    stream_options: dict[str, Any] | None = None
    service_tier: Literal['auto', 'default', 'flex', 'priority', 'scale'] | None = None
    previous_response_id: str | None = None
    truncation: Literal['disabled'] | None = None
    user: str | None = Field(default=None, max_length=256)

    def chat_body(self) -> ChatBody:
        if self.store or self.background or self.previous_response_id:
            raise AppError(
                'unsupported_feature', 'Send response history in input with store=false and background=false', 400
            )
        messages: list[dict[str, Any]] = []
        if self.instructions:
            messages.append({'role': 'developer', 'content': self.instructions})
        items: Sequence[dict[str, Any]] = (
            [{'role': 'user', 'content': self.input}] if isinstance(self.input, str) else self.input
        )
        for item in items:
            add_input_message(messages, item)
        options = self.model_dump(
            include={
                'model',
                'stream',
                'temperature',
                'top_p',
                'parallel_tool_calls',
                'reasoning',
                'service_tier',
                'user',
            },
            exclude_none=True,
        )
        if self.reasoning:
            options['reasoning'] = {k: v for k, v in self.reasoning.items() if k != 'summary'}
        output_format = (self.text or {}).get('format')
        if output_format:
            options['response_format'] = (
                {
                    'type': 'json_schema',
                    'json_schema': {key: val for key, val in output_format.items() if key != 'type'},
                }
                if isinstance(output_format, dict) and output_format.get('type') == 'json_schema'
                else output_format
            )
        if self.stream_options:
            options['stream_options'] = self.stream_options
        choice = self.tool_choice
        if isinstance(choice, dict):
            choice = {'type': choice.get('type'), 'function': {'name': choice.get('name')}}
        try:
            return ChatBody.model_validate(
                {
                    **options,
                    'messages': messages,
                    'max_completion_tokens': self.max_output_tokens,
                    'tools': [
                        {'type': item.get('type'), 'function': {key: val for key, val in item.items() if key != 'type'}}
                        for item in self.tools
                    ],
                    'tool_choice': choice,
                }
            )
        except ValidationError:
            raise AppError('invalid_request', 'Invalid response input or model options', 400) from None


def chat_part(part: Any) -> dict[str, Any]:
    if not isinstance(part, dict):
        raise AppError('invalid_request', 'Invalid content part', 400)
    match part.get('type'):
        case 'input_text' | 'output_text':
            return {'type': 'text', 'text': part.get('text')}
        case 'input_image':
            return {
                'type': 'image_url',
                'image_url': {
                    'url': part.get('image_url'),
                    'detail': part.get('detail'),
                },
            }
        case 'input_file':
            return {'type': 'file', 'file': {'filename': part.get('filename'), 'file_data': part.get('file_data')}}
        case _:
            return part


def add_input_message(messages: list[dict[str, Any]], item: dict[str, Any]) -> None:
    match item.get('type', 'message'):
        case 'message':
            content = item.get('content')
            messages.append(
                {
                    'role': item.get('role'),
                    'content': [chat_part(part) for part in content] if isinstance(content, list) else content,
                }
            )
        case 'function_call':
            call = {
                'id': item.get('call_id'),
                'type': 'function',
                'function': {'name': item.get('name'), 'arguments': item.get('arguments')},
            }
            if messages and messages[-1].get('tool_calls'):
                messages[-1]['tool_calls'].append(call)
            else:
                messages.append({'role': 'assistant', 'content': None, 'tool_calls': [call]})
        case 'function_call_output':
            messages.append({'role': 'tool', 'tool_call_id': item.get('call_id'), 'content': item.get('output')})
        case 'reasoning':
            # Provider-generated reasoning summaries are display context, not executable instructions.
            return
        case _:
            raise AppError('invalid_request', 'Unsupported Responses input item', 400)


def text_part(text: str) -> dict[str, object]:
    return {'type': 'output_text', 'text': text, 'annotations': [], 'logprobs': []}


def text_item(run: RunSnapshot, *, complete: bool = True) -> dict[str, object]:
    return {
        'id': 'msg_' + run.id.hex,
        'type': 'message',
        'role': 'assistant',
        'status': 'completed' if complete else 'in_progress',
        'content': [text_part(run.text)] if complete else [],
    }


def function_items(run: RunSnapshot) -> list[dict[str, Any]]:
    items = []
    for index, call in enumerate(wire_tool_calls(run)):
        function = call['function']
        assert isinstance(function, dict)
        items.append(
            {
                'type': 'function_call',
                'id': f'fc_{run.id.hex}_{index}',
                'call_id': call['id'],
                'status': 'completed',
                **function,
            }
        )
    return items


def response_message(body: ResponseBody, run: RunSnapshot, status: str) -> dict[str, object]:
    completed = status in {'completed', 'incomplete'}
    return {
        'id': 'resp_' + run.id.hex,
        'object': 'response',
        'created_at': int(run.created_at.timestamp()),
        'completed_at': None,
        'model': str(body.model),
        'status': status,
        'error': {'code': run.error.code, 'message': run.error.message} if status == 'failed' and run.error else None,
        'incomplete_details': {'reason': 'max_output_tokens'} if status == 'incomplete' else None,
        'instructions': body.instructions,
        'metadata': body.metadata or {},
        'store': False,
        'parallel_tool_calls': body.parallel_tool_calls is not False,
        'tool_choice': body.tool_choice or 'auto',
        'tools': body.tools,
        'temperature': body.temperature,
        'top_p': body.top_p,
        'max_output_tokens': body.max_output_tokens,
        'text': body.text,
        'reasoning': body.reasoning,
        'usage': response_usage(run) if completed else None,
        'output': ([text_item(run)] if run.text else []) + function_items(run) if completed else [],
    }


class ResponseDocument(BaseModel):
    id: str = Field(description='平台生成的 resp_ 标识。')
    created_at: int = Field(description='请求受理时间，Unix 秒。')
    model: UUID = Field(description='本次调用的平台模型 ID。')
    status: Literal['completed', 'incomplete'] = Field(description='回复完成或触达输出上限。')
    output: list[dict[str, object]] = Field(description='输出项依次包含回复消息或函数调用。')
    usage: dict[str, object] | None = Field(description='输入、输出和明细用量，无法确认时为 null。')
    metadata: ClientMetadata = Field(description='本次请求提供的元数据。')
    object: Literal['response']


@router.post(
    '/responses',
    response_model=None,
    responses={200: {'model': ResponseDocument}},
    openapi_extra={'x-required-scopes': ['models:invoke'], 'x-streaming': True},
)
async def create_response(
    body: ResponseBody, request: Request, container: ContainerDependency
) -> JSONResponse | StreamingResponse:
    run, owner_id, token = await admit_chat(body.chat_body(), request, container)
    if body.stream:
        return LifecycleStream(
            response_frames(body, request, container, run, owner_id, token), lambda: cancel(container, run.id, owner_id)
        )
    result = await wait_result(container, request, run, owner_id, token, scope='models:invoke')
    return JSONResponse(
        response_message(body, result, 'incomplete' if result.finish_reason == 'length' else 'completed')
    )


async def response_frames(
    body: ResponseBody,
    request: Request,
    container: ContainerDependency,
    run: RunSnapshot,
    owner_id: UUID,
    token: str,
) -> AsyncIterator[str]:
    sequence = 0

    def emit(event_type: str, **data: object) -> str:
        nonlocal sequence
        value = frame({'type': event_type, 'sequence_number': sequence, **data}, event=event_type)
        sequence += 1
        return value

    initial = response_message(body, run, 'in_progress')
    yield emit('response.created', response=initial)
    yield emit('response.in_progress', response=initial)
    sent = ''
    try:
        async for snapshot in snapshots(container, request, run.id, owner_id, token, scope='models:invoke'):
            item_id = 'msg_' + run.id.hex
            text_location = {'item_id': item_id, 'output_index': 0, 'content_index': 0}
            if snapshot.text != sent:
                if not snapshot.text.startswith(sent):
                    raise AppError('provider_unavailable', 'Model request did not complete', 502)
                if not sent:
                    yield emit('response.output_item.added', output_index=0, item=text_item(snapshot, complete=False))
                    yield emit('response.content_part.added', **text_location, part=text_part(''))
                yield emit('response.output_text.delta', **text_location, delta=snapshot.text[len(sent) :], logprobs=[])
                sent = snapshot.text
            if snapshot.status == 'completed':
                if sent:
                    yield emit('response.output_text.done', **text_location, text=sent, logprobs=[])
                    yield emit('response.content_part.done', **text_location, part=text_part(sent))
                    yield emit('response.output_item.done', output_index=0, item=text_item(snapshot))
                for index, call in enumerate(function_items(snapshot), start=int(bool(sent))):
                    yield emit(
                        'response.output_item.added',
                        output_index=index,
                        item={**call, 'arguments': '', 'status': 'in_progress'},
                    )
                    arguments = call['arguments']
                    location = {'item_id': call['id'], 'output_index': index}
                    for offset in range(0, len(arguments), 1024):
                        yield emit(
                            'response.function_call_arguments.delta',
                            **location,
                            delta=arguments[offset : offset + 1024],
                        )
                    yield emit(
                        'response.function_call_arguments.done', **location, arguments=arguments, name=call['name']
                    )
                    yield emit('response.output_item.done', output_index=index, item=call)
                status = 'incomplete' if snapshot.finish_reason == 'length' else 'completed'
                yield emit(f'response.{status}', response=response_message(body, snapshot, status))
            elif snapshot.status in TERMINAL_STATUSES:
                error = terminal_error(snapshot)
                yield emit(
                    'response.failed',
                    response={
                        **response_message(body, snapshot, 'failed'),
                        'error': {'code': error.code, 'message': error.message},
                    },
                )
    except AppError as error:
        yield emit('error', code=error.code, message=error.message, param=None)
