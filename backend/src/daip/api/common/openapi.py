"""One app, real APIRoutes/DTOs, separate protocol documents."""

from copy import deepcopy
from http import HTTPStatus
from typing import Any, Literal

from fastapi import FastAPI, Response
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel

from daip.api.common.dependencies import PrincipalDependency
from daip.api.common.examples import add_examples
from daip.api.common.openapi_descriptions import describe_public_documentation
from daip.api.common.platform_access import console_access
from daip.api.common.transport import FILE_LIMIT, MULTIPART_LIMIT


class ResourceError(BaseModel):
    code: str
    message: str
    details: dict[str, Any] | None
    request_id: str


class ResourceErrorEnvelope(BaseModel):
    error: ResourceError


class InferenceError(BaseModel):
    message: str
    type: str
    param: str | None
    code: str


class InferenceErrorEnvelope(BaseModel):
    error: InferenceError


class ConsoleError(BaseModel):
    code: str
    message: str
    details: dict[str, Any] | None = None


class ConsoleErrorEnvelope(BaseModel):
    error: ConsoleError


def header(description: str) -> dict[str, Any]:
    return {'description': description, 'schema': {'type': 'string'}}


def error_schemas(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema(ref_template='#/components/schemas/{model}')
    definitions = schema.pop('$defs', {})
    return {**definitions, model.__name__: schema}


def _describe_preconditions(operation: dict[str, Any], responses: dict[str, Any]) -> None:
    params = operation.get('parameters', [])
    for param in params:
        if param['name'] == 'If-Match':
            param['required'] = True
            param['description'] = '当前资源的强 ETag；缺少返回 428，陈旧返回 412。'
            for status in (412, 428):
                responses[str(status)] = {
                    'description': HTTPStatus(status).phrase,
                    'content': {'application/json': {'schema': {'$ref': '#/components/schemas/ResourceErrorEnvelope'}}},
                }
        elif param['name'] == 'Range':
            param['description'] = '可选的单个字节范围。不传时下载完整文件；传入 bytes=0-1023 仅下载前 1024 字节。'
        elif param['name'] == 'Idempotency-Key':
            param['required'] = False
            param['description'] = (
                '可选的单个 UUID。省略时每次请求按新提交处理，不保证跨请求去重；可靠重试须为同一业务操作生成一次键并复用。'
                '相同应用、操作及键永久标识一次请求，相同内容返回原结果，不同内容返回 409；'
                '响应快照保留 24 小时，过期重放返回 409 和当前允许的原结果引用。'
            )


def _describe_range(responses: dict[str, Any]) -> None:
    responses['200']['content'] = {'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary'}}}
    for content_status in ('200', '206'):
        response = responses.setdefault(content_status, deepcopy(responses['200']))
        response['description'] = '文件内容' if content_status == '200' else '请求的字节范围'
        response['headers'].update(
            {
                key: header(description)
                for key, description in {
                    'Content-Range': '206 时的字节范围及文件总长。',
                    'Accept-Ranges': 'bytes',
                    'Content-Length': '本次返回的字节数。',
                    'ETag': '文件强状态版本 ETag，与该文件的元数据版本一致，可用于 If-Match。',
                }.items()
            }
        )
        response['headers']['ETag']['example'] = '"file-1"'
    responses['416'] = {
        'description': '无效或不可满足的单范围请求',
        'headers': {
            'Content-Range': header('bytes */总长'),
            'X-Request-ID': header('服务端请求 ID'),
        },
        'content': {'application/json': {'schema': {'$ref': '#/components/schemas/ResourceErrorEnvelope'}}},
    }


def _describe_resource(operation: dict[str, Any]) -> None:
    responses = operation['responses']
    for status in (400, 401, 403, 404, 409, 413, 415, 422, 429, 500, 503):
        responses[str(status)] = {
            'description': HTTPStatus(status).phrase,
            'content': {'application/json': {'schema': {'$ref': '#/components/schemas/ResourceErrorEnvelope'}}},
        }
    _describe_preconditions(operation, responses)
    for status, response in responses.items():
        headers = response.setdefault('headers', {})
        headers['X-Request-ID'] = header('服务端请求 ID，错误 envelope 中为同一值。')
        if status == '429':
            headers['Retry-After'] = header('再次请求前等待的秒数。')
        if status == '401':
            headers['WWW-Authenticate'] = header('Bearer')
        if status in {'201', '202'}:
            headers['Location'] = header('新资源或原生异步 operation 的相对 URL。')
        if status.startswith('2') and 'ETag' in operation.get('x-response-headers', []):
            headers['ETag'] = header('当前资源的强版本 ETag；修改时原样发送 If-Match。')
    if operation.get('x-supports-range'):
        _describe_range(responses)
    if operation.get('x-transport-policy') == 'multipart_file':
        operation['description'] = (
            f'仅接受一个二进制 file 和一个 purpose 字段。文件最多 {FILE_LIMIT} 字节；含 multipart 开销的请求最多 {MULTIPART_LIMIT} 字节。'
        )
    if operation.get('x-transport-policy') == 'bodyless':
        operation['description'] = (operation.get('description', '') + '\n此操作不发送请求体。').strip()


def _describe_inference(operation: dict[str, Any], path: str) -> None:
    responses = operation['responses']
    statuses: tuple[int, ...] = (400, 401, 403, 404, 409, 413, 429, 500, 502, 503)
    descriptions = {
        400: '请求字段或请求体无效。上游模型拒绝调用参数时返回 provider_invalid_request。',
        504: '模型执行超时或等待模型结果超时。',
    }
    if operation.get('x-streaming'):
        operation['description'] = (
            'stream=true 返回 SSE data 帧。正常结束时收到 data: [DONE]，流内失败时收到推理错误对象。'
        )
        responses['200'].setdefault('content', {})['text/event-stream'] = {'schema': {'type': 'string'}}
    if path in {'/v1/chat/completions', '/v1/responses', '/v1/embeddings', '/v1/rerank'}:
        statuses += (504,)
    if path.endswith('/files/{file_id}/download') and path.startswith('/v1/agents/'):
        for file_status in ('200', '206'):
            responses[file_status]['headers'] = {
                'Content-Disposition': header('文件名，使用 UTF-8 编码。'),
                'Accept-Ranges': header('bytes'),
                'Content-Length': header('本次返回的字节数。'),
                'ETag': header('文件内容 SHA-256。'),
            }
        responses['206']['headers']['Content-Range'] = header('文件片段的范围和文件总长。')
        responses['416']['headers'] = {'Content-Range': header('bytes */总长')}
    if path == '/v1/responses':
        operation['description'] = (
            'OpenAI Responses 单次调用。多轮对话通过 input 回传历史消息和工具结果。'
            'stream=true 返回 Responses 命名事件；也支持函数工具、媒体输入与 JSON Schema。'
        )
    if path == '/v1/chat/completions':
        operation['description'] += (
            '\n客户端断开时请求取消在途模型调用。可用 max_completion_tokens 或 max_tokens 设置输出上限，实际值以模型配置为上限。'
            'stream_options.include_usage=true 时，在 [DONE] 前返回 choices 为空的用量帧。'
            '视觉模型可接收 content 中的 text 与 image_url。图片使用 HTTPS URL 或 Base64 Data URL。'
            'response_format.type=json_object 请求 JSON 对象，json_schema 使用上游支持的结构化输出。'
            '兼容 n=1、metadata、seed、logprobs、top_logprobs、service_tier 和可选流式混淆字段。'
            '媒体输入取决于上游模型，请求体上限 8 MiB。'
            'tools 和 tool_choice 声明客户端工具；执行后用 role=tool 和原 tool_call_id 回传结果。'
            'thinking_budget 及推理开关由所选模型和上游连接支持情况决定。'
        )
    if path.startswith('/v1/agents/') and path.endswith('/chat/completions'):
        statuses += (422, 504)
        descriptions.update(
            {
                400: '请求字段无效或模型不支持所需参数。工具由平台提供，客户端只提交对话字段。',
                403: '密钥或账号缺少调用权限。',
                404: '助手不可用、应用绑定或会话归属不匹配，或绑定的技能已失效。',
                409: '同一编号的请求不一致、会话正在回复或回合已取消。',
                422: '请求缺少稳定编号、Idempotency-Key 格式无效或触发上下文限制。',
                429: '请求、并发、Token 或预算超限，工具后的模型调用也会校验额度。',
                502: '模型调用未完成。脚本错误可由模型解释时，成功响应中 skill_execution 为 failed。',
            }
        )
        descriptions[504] = '知识准备或模型执行超时，或等待模型结果超时。'
        operation['description'] = (
            operation.get('description', '')
            + '\n提交 user 和本轮 message，必须提供 Idempotency-Key 或 client_request_id（UUID）。'
            '首轮省略 conversation_id，续聊使用响应中的 conversation_id 及相同的 user。'
            '\n助手按需调用 get_current_time 获取北京时间，或由 run_skill_script 在沙盒执行绑定的技能脚本。'
            '使用支持工具调用的模型。脚本还要求应用所属账号拥有技能使用和智能助手执行技能脚本权限。'
            '缺少脚本执行权限时，助手仍可使用技能说明并返回 HTTP 200。'
            '若本轮未调用脚本，JSON 和 SSE 结束帧均省略 skill_execution 和 output_files。'
            '脚本执行失败时检查 skill_execution=failed。需要文件时请核对 output_files 中的文件编号。'
            '无需提交 tools 或回传工具结果。最终回答见 choices[0].message.content，流式正文见 delta.content。'
            '脚本状态 skill_execution 和生成的 output_files 随 JSON 或 SSE 结束帧返回，文件通过原回合下载。'
            'usage 合计本轮首次推理及工具后续推理。摘要和检索用量单独记录。\n'
            '默认等待知识准备最多 30 秒，准备完成后在同一次请求中返回 JSON 或流式 SSE。'
            '默认等待超时返回 HTTP 504。stream_options.include_progress=true 时提前打开 SSE，'
            '通过 progress 事件报告阶段，等待超时通过流内错误返回。'
            'stream_options.include_usage=true 时在 [DONE] 前发送 choices 为空的用量帧，未知用量为 null。'
            '携带 Prefer: respond-async 时优先返回 202，按 polling_url 轮询。'
            '公开回执包含进度、错误和主运行，run.status=completed 时可从 run.text 读取回答。'
            '需要标准 JSON 或 SSE 时，使用原请求体和 UUID 重发，且移除 Prefer: respond-async。'
            '知识准备期间断线，已接纳的准备可继续。生成期间断线，已有登记成果文件的回合继续执行，否则请求取消。'
            '回合完成后用原密钥、原 UUID 和相同请求体重试，可取回原文件，无需再次执行脚本或重复扣费。'
            '主动停止仍会请求取消在途回合。'
            '使用原密钥、user 和请求 UUID 查询或停止同一回合，路径见智能体回合接口。'
            '请先核实脚本执行结果。确认失败或取消后，新回合使用新 UUID。'
        )
    if path in {'/v1/chat/completions', '/v1/responses', '/v1/embeddings', '/v1/rerank'} or (
        path.startswith('/v1/agents/') and path.endswith('/chat/completions')
    ):
        descriptions[429] = (
            descriptions.get(429, '平台限流或额度受限。')
            + 'provider_rate_limited 表示模型服务商限制请求，请降低频率或稍后重试。'
        )
        descriptions[502] = descriptions.get(502, '上游模型调用失败。') + (
            'provider_insufficient_balance 表示服务商欠费或余额不足，provider_quota_exhausted 表示服务商配额已用尽。请先联系管理员处理。'
        )
    responses.pop('422', None)
    for status in statuses:
        responses.setdefault(
            str(status),
            {
                'description': descriptions.get(status, HTTPStatus(status).phrase),
                'content': {'application/json': {'schema': {'$ref': '#/components/schemas/InferenceErrorEnvelope'}}},
            },
        )
    for response in responses.values():
        response.setdefault('headers', {})['X-Request-ID'] = header('服务端请求 ID，用于请求诊断。')
    responses['429']['headers']['Retry-After'] = header('已知重试窗口时返回建议等待的秒数。')


def _describe_console(operation: dict[str, Any]) -> None:
    responses = operation['responses']
    if operation.get('x-transport-policy') in {'binary_file', 'binary_skill'}:
        operation['requestBody'] = {
            'required': True,
            'content': {'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary'}}},
        }
    for status in (401, 403, 409, 422):
        responses[str(status)] = {
            'description': HTTPStatus(status).phrase,
            'content': {'application/json': {'schema': {'$ref': '#/components/schemas/ConsoleErrorEnvelope'}}},
        }


def describe_protocols(document: dict[str, Any]) -> dict[str, Any]:
    schemas = document.setdefault('components', {}).setdefault('schemas', {})
    for model in (ResourceErrorEnvelope, InferenceErrorEnvelope, ConsoleErrorEnvelope):
        schemas.update(error_schemas(model))
    for path, methods in document['paths'].items():
        for method, operation in methods.items():
            if method not in {'get', 'post', 'put', 'patch', 'delete'}:
                continue
            if path.startswith('/api/v1/'):
                _describe_resource(operation)
            elif path.startswith('/v1/'):
                _describe_inference(operation, path)
            elif operation.get('security'):
                _describe_console(operation)
    return document


def generate_schema(app: FastAPI, prefix: str | None = None) -> dict[str, Any]:
    routes = [
        context
        for context in iter_route_contexts(app.routes)
        if isinstance(context.original_route, APIRoute)
        and (prefix is None or (context.path_format or '').startswith(prefix))
    ]
    result = get_openapi(
        title='DAIP 资源 API v1' if prefix == '/api/v1/' else 'DAIP',
        version='1.1.0',
        openapi_version='3.1.0',
        description=(
            '异步接纳不代表执行完成，须核对 operation 或运行终态。资源任务使用所属 Bearer Key 查询返回的 operation 地址。'
            '执行错误 execution_conflict / execution_unavailable 表示数据库问题，execution_failed 表示模型调用前的内部准备异常，'
            'inference_failed 表示模型调用开始后未正常完成；权限、资源和供应商错误也可能使用具体错误码。'
            '请结合错误消息与运行／用量状态判断是否重试。用量为 unknown 时保留预占等待核对，避免直接重发模型请求。'
        ),
        routes=routes,
    )
    result = describe_protocols(result)
    add_examples(result, routes)
    describe_public_documentation(result)
    return result


def install_openapi(app: FastAPI) -> None:
    def global_schema() -> dict[str, Any]:
        if app.openapi_schema is None:
            app.openapi_schema = generate_schema(app)
        return app.openapi_schema

    app.openapi = global_schema  # type: ignore[method-assign]

    @app.get('/api/developer/openapi/{group}-v1.json', include_in_schema=False)
    @console_access('developer:read')
    async def developer_schema(
        group: Literal['resources', 'inference'], response: Response, _principal: PrincipalDependency
    ) -> dict[str, Any]:
        response.headers['Cache-Control'] = 'private, no-store'
        return generate_schema(app, '/api/v1/' if group == 'resources' else '/v1/')

    @app.get('/api/developer/docs/{group}', include_in_schema=False)
    @console_access('developer:read')
    async def developer_docs(group: Literal['resources', 'inference'], _principal: PrincipalDependency) -> HTMLResponse:
        response = get_swagger_ui_html(
            openapi_url=f'/api/developer/openapi/{group}-v1.json',
            title='DAIP 资源 API v1' if group == 'resources' else 'DAIP 推理 API',
            swagger_ui_parameters={'validatorUrl': None},
        )
        response.headers['Cache-Control'] = 'private, no-store'
        return response
