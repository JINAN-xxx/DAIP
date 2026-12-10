import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from daip.api.common.resource_protocol import is_resource, resource_error
from daip.api.inference.errors import error_payload
from daip.api.inference.response_api import ResponseBody
from daip.api.inference.schemas import ChatBody
from daip.shared.errors import AppError

logger = logging.getLogger(__name__)

CHAT_PARAMETER_NAMES = (
    frozenset(ChatBody.model_fields)
    | frozenset(ResponseBody.model_fields)
    | {
        'tools',
        'tool_choice',
        'parallel_tool_calls',
        'response_format',
        'reasoning_content',
        'n',
        'metadata',
        'max_output_tokens',
        'functions',
        'function_call',
        'service_tier',
        'store',
    }
)


def chat_invalid_parameters(error: RequestValidationError) -> list[str]:
    fields: set[str] = set()
    for item in error.errors():
        match item.get('loc', ()):
            case ('body', 'messages', int(), str(name), *_) if name in {
                'role',
                'content',
                'tool_calls',
                'tool_call_id',
                'reasoning_content',
                'name',
            }:
                fields.add(f'messages.{name}')
            case ('body', str(field), *_) if field in CHAT_PARAMETER_NAMES:
                fields.add(field)
    return sorted(fields)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, error: AppError) -> JSONResponse:
        _request.state.public_error_code = error.code
        if is_resource(_request.scope):
            return resource_error(_request, error.code, error.message, error.status_code, error.details)
        headers = {}
        if (retry_after := error.retry_after) is not None:
            headers['Retry-After'] = str(retry_after)
        if _request.url.path.startswith('/v1/'):
            if error.status_code == status.HTTP_401_UNAUTHORIZED:
                headers['WWW-Authenticate'] = 'Bearer'
            return JSONResponse(
                error_payload(error.code, error.message, error.status_code),
                status_code=error.status_code,
                headers=headers,
            )
        payload: dict[str, object] = {'code': error.code, 'message': error.message}
        if error.details is not None:
            payload['details'] = error.details
        return JSONResponse(
            {'error': payload},
            status_code=error.status_code,
            headers=headers,
        )

    @app.exception_handler(HTTPException)
    async def http_error_handler(request: Request, error: HTTPException) -> JSONResponse:
        request.state.public_error_code = (
            'not_found' if error.status_code == status.HTTP_404_NOT_FOUND else 'invalid_request'
        )
        if is_resource(request.scope):
            return resource_error(
                request,
                'not_found' if error.status_code == status.HTTP_404_NOT_FOUND else 'invalid_request',
                '资源不存在' if error.status_code == status.HTTP_404_NOT_FOUND else '请求无效',
                error.status_code,
                headers=error.headers,
            )
        if request.url.path.startswith('/v1/'):
            return JSONResponse(
                error_payload(
                    'not_found' if error.status_code == status.HTTP_404_NOT_FOUND else 'invalid_request',
                    'Not found' if error.status_code == status.HTTP_404_NOT_FOUND else 'Invalid request',
                    error.status_code,
                ),
                status_code=error.status_code,
                headers=error.headers,
            )
        return JSONResponse({'detail': error.detail}, status_code=error.status_code, headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, _error: RequestValidationError) -> JSONResponse:
        _request.state.public_error_code = 'invalid_request'
        if is_resource(_request.scope):
            return resource_error(_request, 'invalid_request', '请求字段无效', 422)
        if _request.url.path.startswith('/v1/'):
            params = (
                chat_invalid_parameters(_error)
                if _request.url.path in {'/v1/chat/completions', '/v1/responses'}
                else []
            )
            message = 'Invalid request fields'
            if params:
                message = f'{message}: {", ".join(params)}'
                logger.info('Chat completion rejected request fields %s', ', '.join(params))
            return JSONResponse(
                error_payload('invalid_request', message, 400, param=params[0] if params else None),
                status_code=400,
            )
        # FastAPI's default response includes raw request input, including secrets.
        return JSONResponse({'error': {'code': 'invalid_request', 'message': '请求字段无效'}}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected_error_handler(_request: Request, error: Exception) -> JSONResponse:
        if is_resource(_request.scope):
            return resource_error(_request, 'internal_error', '服务暂时不可用', 500)
        # Exception strings from provider and database libraries can contain credentials.
        logger.error('Unhandled request failure (%s)', type(error).__name__)
        if _request.url.path.startswith('/v1/'):
            return JSONResponse(error_payload('internal_error', 'Service unavailable', 500), status_code=500)
        return JSONResponse({'error': {'code': 'internal_error', 'message': '服务暂时不可用'}}, status_code=500)
