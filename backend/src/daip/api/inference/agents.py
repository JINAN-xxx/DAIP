import asyncio
from collections.abc import AsyncIterator
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPBearer

from daip.api.common.auth import bearer
from daip.api.common.contracts import EmptyRequest
from daip.api.common.dependencies import ContainerDependency
from daip.api.common.file_content import file_content_response
from daip.api.inference.errors import error_payload
from daip.api.inference.responses import (
    AgentCompletionResponse,
    AgentPreparationResponse,
    AgentPreparationRun,
    AgentPreparationStatus,
    AgentRequestStatus,
)
from daip.api.inference.schemas import AgentRequestCancel
from daip.api.inference.streaming import (
    AgentClientDisconnected,
    LifecycleStream,
    agent_tool_result,
    cancel,
    chat_frames,
    chat_response,
    frame,
    known_usage,
)
from daip.modules.agents.public import AgentPublicRequest, AssistantApiHistory, AssistantConversationInfo
from daip.modules.developer.public import DeveloperIdentity
from daip.modules.knowledge.public import PREPARATION_TERMINAL, PreparationInfo
from daip.runtime.contracts import RunSnapshot
from daip.shared.errors import AppError
from daip.shared.principal import Principal

router = APIRouter(prefix='/v1/agents', tags=['public agents'], dependencies=[Depends(HTTPBearer(auto_error=False))])
PREPARATION_WAIT_SECONDS = 30
PREPARATION_POLL_SECONDS = 0.5


async def preparation_updates(
    container: ContainerDependency, request: Request, token: str, agent_id: UUID, current: PreparationInfo
) -> AsyncIterator[PreparationInfo]:
    deadline = monotonic() + PREPARATION_WAIT_SECONDS
    last_state = None
    while True:
        state = (current.status, current.phase)
        finished = current.run is not None or current.status in PREPARATION_TERMINAL
        if finished or state != last_state:
            yield current
            last_state = state
        if finished:
            return
        try:
            async with asyncio.timeout(deadline - monotonic()):
                if await request.is_disconnected():
                    raise AgentClientDisconnected
                await asyncio.sleep(PREPARATION_POLL_SECONDS)
                current = await container.agent_preparations.get(token, agent_id, current.id)
        except TimeoutError:
            raise AppError('knowledge_preparation_wait_timeout', '等待知识库准备超时，请查询原请求状态', 504) from None


def prepared_run(status: PreparationInfo) -> RunSnapshot:
    if status.run is not None:
        return status.run
    error = status.error
    code = error.code if error else 'knowledge_preparation_failed'
    error_status = (
        409
        if status.status == 'cancelled'
        else {'knowledge_timeout': 504, 'rate_limit_exceeded': 429, 'provider_rate_limited': 429}.get(code, 502)
    )
    details: dict[str, object] | None = {'retry_after': status.retry_after} if status.retry_after is not None else None
    raise AppError(code, error.message if error else '知识库准备未完成', error_status, details=details)


async def authorized_model(
    container: ContainerDependency, identity: DeveloperIdentity, agent_id: UUID, run_id: UUID
) -> UUID:
    async with container.database.sessions() as session:
        return await container.knowledge_preparation.authorize_public_run(session, identity, agent_id, run_id)


def stream_preparation(
    container: ContainerDependency,
    request: Request,
    token: str,
    agent_id: UUID,
    identity: DeveloperIdentity,
    conversation_id: UUID,
    prepared: PreparationInfo,
    body: AgentPublicRequest,
) -> StreamingResponse:
    run_id = prepared.run.id if prepared.run is not None else None

    async def content() -> AsyncIterator[str]:
        nonlocal run_id
        status = prepared
        try:
            async for status in preparation_updates(container, request, token, agent_id, prepared):
                if status.run is not None:
                    run_id = status.run.id
                yield frame(
                    {'phase': 'knowledge_preparation', 'step': status.phase, 'status': status.status},
                    event='progress',
                )
            run = prepared_run(status)
            model_id = await authorized_model(container, identity, agent_id, run.id)
            async for chunk in chat_frames(
                container,
                request,
                run,
                identity.owner_id,
                token,
                model_id,
                scope='agents:invoke',
                conversation_id=conversation_id,
                stream_options=body.stream_options,
            ):
                yield chunk
        except AgentClientDisconnected:
            return
        except AppError as error:
            yield frame(error_payload(error.code, error.message, error.status_code))

    async def cleanup() -> None:
        if run_id is not None:
            await cancel(container, run_id, identity.owner_id, disconnected=True)

    return LifecycleStream(content(), cleanup)


def preparation_receipt(prepared: PreparationInfo, conversation_id: UUID) -> JSONResponse:
    headers = {'Retry-After': '1', 'Preference-Applied': 'respond-async', 'Cache-Control': 'no-store'}
    if prepared.polling_url:
        headers['Location'] = prepared.polling_url
    status = AgentPreparationStatus.model_validate(prepared, from_attributes=True)
    content = AgentPreparationResponse(**status.model_dump(), conversation_id=conversation_id)
    return JSONResponse(content.model_dump(mode='json'), status_code=202, headers=headers)


@router.post(
    '/{agent_id}/chat/completions',
    response_model=None,
    responses={
        200: {'model': AgentCompletionResponse},
        202: {
            'model': AgentPreparationResponse,
            'description': '已接纳异步知识准备。',
            'headers': {
                'Location': {'description': '知识准备查询地址。', 'schema': {'type': 'string'}},
                'Retry-After': {'description': '下次查询前等待的秒数。', 'schema': {'type': 'string'}},
                'Preference-Applied': {'schema': {'type': 'string', 'const': 'respond-async'}},
            },
        },
    },
    openapi_extra={
        'x-required-scopes': ['agents:invoke'],
        'x-streaming': True,
        'parameters': [
            {
                'name': 'Prefer',
                'in': 'header',
                'description': '发送 respond-async 可在需要知识准备时先取得 202 回执。',
                'schema': {'type': 'string'},
            }
        ],
    },
)
async def chat(
    agent_id: UUID,
    body: AgentPublicRequest,
    request: Request,
    container: ContainerDependency,
    idempotency_key: Annotated[
        str | None,
        Header(
            alias='Idempotency-Key',
            description='本回合的稳定 UUID。发送本头或 client_request_id，重试沿用原编号。',
        ),
    ] = None,
) -> JSONResponse | StreamingResponse:
    token = bearer(request)
    await container.database.require_schema()
    request_id = body.client_request_id
    header = idempotency_key
    if header:
        try:
            header_id = UUID(header)
        except ValueError:
            raise AppError('invalid_request', 'Idempotency-Key must be a UUID', 422) from None
        if request_id is not None and request_id != header_id:
            raise AppError('idempotency_conflict', 'Request identifiers differ', 409)
        request_id = header_id
    if request_id is None:
        raise AppError('stable_request_id_required', '请提供 client_request_id 或 Idempotency-Key', 422)
    prepared, identity, conversation_id = await container.agent_runs.submit_public(token, agent_id, body, request_id)
    if isinstance(prepared, PreparationInfo):
        respond_async = any(
            preference.partition(';')[0].strip().lower() == 'respond-async'
            for preference in request.headers.get('prefer', '').split(',')
        )
        if respond_async:
            return preparation_receipt(prepared, conversation_id)
        if body.stream and body.stream_options.include_progress:
            return stream_preparation(container, request, token, agent_id, identity, conversation_id, prepared, body)
        status = prepared
        async for update in preparation_updates(container, request, token, agent_id, prepared):
            status = update
        prepared = prepared_run(status)
    model_id = await authorized_model(container, identity, agent_id, prepared.id)
    return await chat_response(
        container,
        request,
        prepared,
        identity.owner_id,
        token,
        model_id,
        stream=body.stream,
        scope='agents:invoke',
        conversation_id=conversation_id,
        stream_options=body.stream_options,
    )


AssistantApiUser = Annotated[str, Query(min_length=1, max_length=128)]


async def agent_resource_identity(
    request: Request,
    container: ContainerDependency,
    user: str,
    scope: Literal['agents:invoke', 'agents:history_read', 'agents:history_delete'],
) -> DeveloperIdentity:
    try:
        AgentPublicRequest.nonblank(user)
    except ValueError:
        raise AppError('invalid_request', 'Invalid user identifier', 400) from None
    token = bearer(request)
    await container.database.require_schema()
    async with container.database.sessions.begin() as session:
        identity = await container.keys.authenticate(session, token, lock=True, scope=scope)
        request.state.public_resource_identity = identity
        await container.resource_limits.consume(session, identity)
    return identity


@router.get(
    '/{agent_id}/requests/{client_request_id}',
    summary='查询智能体回合',
    response_model_exclude_unset=True,
    description='使用原密钥和相同的 user 查询。完成后从 run.text 读取正文，从顶层 usage 和 output_files 读取用量及成果文件。',
    openapi_extra={'x-required-scopes': ['agents:invoke']},
)
async def api_request_status(
    agent_id: UUID,
    client_request_id: UUID,
    request: Request,
    response: Response,
    container: ContainerDependency,
    user: AssistantApiUser,
) -> AgentRequestStatus:
    return await request_status(agent_id, client_request_id, request, response, container, user)


@router.post(
    '/{agent_id}/requests/{client_request_id}/cancel',
    summary='停止智能体回合',
    response_model_exclude_unset=True,
    description='使用发起回合的原密钥和相同的 user 停止。cancel_requested 表示正在停止。',
    openapi_extra={'x-required-scopes': ['agents:invoke']},
)
async def cancel_api_request(
    agent_id: UUID,
    client_request_id: UUID,
    request: Request,
    response: Response,
    container: ContainerDependency,
    body: AgentRequestCancel,
) -> AgentRequestStatus:
    return await request_status(agent_id, client_request_id, request, response, container, body.user, stopping=True)


async def request_status(
    agent_id: UUID,
    client_request_id: UUID,
    request: Request,
    response: Response,
    container: ContainerDependency,
    user: str,
    *,
    stopping: bool = False,
) -> AgentRequestStatus:
    identity = await agent_resource_identity(request, container, user, 'agents:invoke')
    current = await container.agent_runs.public_round(identity, agent_id, user, client_request_id, cancel=stopping)
    state = current.result
    run = state.run if isinstance(state, PreparationInfo) else state
    response.headers['Cache-Control'] = 'no-store'
    fields = agent_tool_result(run) if run else {}
    if stopping:
        fields.pop('output_files', None)
    if run:
        fields['usage'] = known_usage(run)
    return AgentRequestStatus(
        client_request_id=client_request_id,
        conversation_id=current.conversation_id,
        status=run.status if run else state.status,
        phase='generation' if run else 'knowledge_preparation',
        run=(
            AgentPreparationRun(
                id=run.id,
                status=run.status,
                text=run.text if run.status == 'completed' and not stopping else '',
                error=run.error,
            )
            if run
            else None
        ),
        error=run.error if run else state.error,
        **fields,
    )


@router.get(
    '/{agent_id}/requests/{client_request_id}/files/{file_id}/download',
    summary='下载智能助手本轮生成的文件',
    description='使用原密钥和相同的 user，传入调用时的 UUID 与 output_files 中的 file_id。支持单段 Range。',
    response_class=Response,
    responses={
        200: {
            'description': '成果文件',
            'content': {'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary'}}},
        },
        206: {
            'description': '指定的文件片段',
            'content': {'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary'}}},
        },
        416: {'description': '请求的文件范围无效。'},
    },
    openapi_extra={
        'x-required-scopes': ['agents:invoke'],
        'parameters': [
            {
                'name': 'Range',
                'in': 'header',
                'description': '可选的单个字节范围，例如 bytes=0-1023。',
                'schema': {'type': 'string'},
            }
        ],
    },
)
async def download_agent_output(
    agent_id: UUID,
    client_request_id: UUID,
    file_id: Annotated[UUID, Path(description='本轮 output_files 中的 file_id。')],
    user: AssistantApiUser,
    request: Request,
    container: ContainerDependency,
) -> Response:
    identity = await agent_resource_identity(request, container, user, 'agents:invoke')
    info, content = await container.agent_runs.public_output_file(identity, agent_id, user, client_request_id, file_id)
    return await file_content_response(request, container, Principal(identity.owner_id, '', False), info, content)


@router.get(
    '/{agent_id}/conversations',
    summary='列出指定用户的智能体 API 会话',
    openapi_extra={'x-required-scopes': ['agents:invoke', 'agents:history_read']},
)
async def list_api_conversations(
    agent_id: UUID,
    request: Request,
    response: Response,
    container: ContainerDependency,
    user: AssistantApiUser,
    before: UUID | None = None,
) -> list[AssistantConversationInfo]:
    identity = await agent_resource_identity(request, container, user, 'agents:history_read')
    response.headers['Cache-Control'] = 'no-store'
    return await container.agent_runs.list_public_conversations(identity, agent_id, user, before)


@router.get(
    '/{agent_id}/conversations/{conversation_id}',
    summary='读取智能体 API 会话历史',
    openapi_extra={'x-required-scopes': ['agents:invoke', 'agents:history_read']},
)
async def api_conversation_history(
    agent_id: UUID,
    conversation_id: UUID,
    request: Request,
    response: Response,
    container: ContainerDependency,
    user: AssistantApiUser,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> AssistantApiHistory:
    identity = await agent_resource_identity(request, container, user, 'agents:history_read')
    response.headers['Cache-Control'] = 'no-store'
    return await container.agent_runs.public_conversation_history(identity, agent_id, conversation_id, user, before)


@router.delete(
    '/{agent_id}/conversations/{conversation_id}',
    summary='删除智能体 API 会话',
    status_code=204,
    openapi_extra={'x-required-scopes': ['agents:invoke', 'agents:history_delete']},
)
async def delete_api_conversation(
    agent_id: UUID,
    conversation_id: UUID,
    request: Request,
    container: ContainerDependency,
    user: AssistantApiUser,
    expected_version: Annotated[int, Query(ge=1)],
) -> Response:
    identity = await agent_resource_identity(request, container, user, 'agents:history_delete')
    await container.agent_runs.delete_public_conversation(identity, agent_id, conversation_id, user, expected_version)
    return Response(status_code=204)


@router.get('/{agent_id}/preparations/{intent_id}', openapi_extra={'x-required-scopes': ['agents:invoke']})
async def preparation(
    agent_id: UUID, intent_id: UUID, request: Request, response: Response, container: ContainerDependency
) -> AgentPreparationStatus:
    result = await container.agent_preparations.get(bearer(request), agent_id, intent_id)
    response.headers['Cache-Control'] = 'no-store'
    return AgentPreparationStatus.model_validate(result, from_attributes=True)


@router.post('/{agent_id}/preparations/{intent_id}/cancel', openapi_extra={'x-required-scopes': ['agents:invoke']})
async def cancel_preparation(
    agent_id: UUID,
    intent_id: UUID,
    request: Request,
    response: Response,
    body: EmptyRequest,
    container: ContainerDependency,
) -> AgentPreparationStatus:
    result = await container.agent_preparations.cancel(bearer(request), agent_id, intent_id)
    response.headers['Cache-Control'] = 'no-store'
    return AgentPreparationStatus.model_validate(result, from_attributes=True)
