from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPBearer

from daip.api.common.dependencies import ContainerDependency
from daip.api.inference.admission import admit
from daip.api.inference.responses import CompletionResponse
from daip.api.inference.schemas import ChatBody
from daip.api.inference.streaming import chat_response
from daip.modules.models.public import ModelMessage
from daip.runtime.contracts import RunSnapshot

router = APIRouter(prefix='/v1', tags=['inference'], dependencies=[Depends(HTTPBearer(auto_error=False))])


@router.post(
    '/chat/completions',
    response_model=None,
    responses={200: {'model': CompletionResponse}},
    openapi_extra={'x-required-scopes': ['models:invoke'], 'x-streaming': True},
)
async def chat(body: ChatBody, request: Request, container: ContainerDependency) -> JSONResponse | StreamingResponse:
    run, owner_id, token = await admit_chat(body, request, container)
    return await chat_response(
        container,
        request,
        run,
        owner_id,
        token,
        body.model,
        stream=body.stream,
        scope='models:invoke',
        stream_options=body.stream_options,
    )


async def admit_chat(body: ChatBody, request: Request, container: ContainerDependency) -> tuple[RunSnapshot, UUID, str]:
    wire_messages = tuple(message.agent_message() for message in body.messages)
    messages = tuple(
        ModelMessage('user' if message.role == 'tool' else message.role, message.content) for message in wire_messages
    )
    rich = bool(body.tools or body.logprobs) or any(
        message.content_parts or message.tool_calls or message.tool_call_id or message.reasoning_content or message.name
        for message in wire_messages
    )
    options = body.model_dump(
        include={
            'temperature',
            'top_p',
            'presence_penalty',
            'frequency_penalty',
            'stop',
            'user',
            'thinking_budget',
            'seed',
            'logprobs',
            'top_logprobs',
        },
        exclude_none=True,
    )
    if body.response_format and body.response_format.type != 'text':
        options['response_format'] = (
            'json_object'
            if body.response_format.type == 'json_object'
            else body.response_format.model_dump(mode='json', exclude_none=True, by_alias=True)
        )
    if body.service_tier not in {None, 'auto', 'default'}:
        options['service_tier'] = body.service_tier
    if body.tools:
        options.update(body.model_dump(include={'tool_choice', 'parallel_tool_calls'}, exclude_none=True))
    if (limit := body.max_completion_tokens or body.max_tokens) is not None:
        options['max_tokens'] = limit
    effort, enabled = body.reasoning_options()
    if enabled is not None:
        options['thinking_enabled'] = enabled
    if effort is not None:
        options['reasoning_effort'] = effort
    return await admit(
        container,
        request,
        'chat',
        messages,
        body,
        options,
        agent_messages=wire_messages if rich else (),
        tools=tuple(item.model_dump(mode='json', exclude_none=True) for item in body.tools),
    )
