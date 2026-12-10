from base64 import b64encode
from struct import pack

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer

from daip.api.common.dependencies import ContainerDependency
from daip.api.inference.admission import admit
from daip.api.inference.responses import EmbeddingResponse
from daip.api.inference.schemas import EmbeddingBody
from daip.api.inference.streaming import known_usage, wait_result
from daip.modules.models.public import ModelMessage
from daip.shared.errors import AppError

router = APIRouter(prefix='/v1', tags=['inference'], dependencies=[Depends(HTTPBearer(auto_error=False))])


@router.post(
    '/embeddings', responses={200: {'model': EmbeddingResponse}}, openapi_extra={'x-required-scopes': ['models:invoke']}
)
async def embeddings(body: EmbeddingBody, request: Request, container: ContainerDependency) -> JSONResponse:
    texts, token_ids = body.embedding_inputs()
    options = body.model_dump(include={'dimensions', 'user'}, exclude_none=True)
    if token_ids:
        options['embedding_token_inputs'] = token_ids
    run, owner_id, token = await admit(
        container,
        request,
        'embedding',
        tuple(ModelMessage('user', value) for value in texts),
        body,
        options,
    )
    result = await wait_result(container, request, run, owner_id, token, scope='models:invoke')
    data = (result.result or {}).get('data')
    if not isinstance(data, list):
        raise AppError('provider_unavailable', 'Upstream provider returned no embedding data', 502)
    if body.encoding_format == 'base64':
        try:
            data = [
                {
                    **item,
                    'embedding': b64encode(pack(f'<{len(item["embedding"])}f', *item['embedding'])).decode('ascii'),
                }
                for item in data
            ]
        except (OverflowError, TypeError, ValueError) as exc:
            raise AppError('provider_unavailable', 'Upstream vector cannot be represented as Float32', 502) from exc
    return JSONResponse({'object': 'list', 'model': str(body.model), 'data': data, 'usage': known_usage(result)})
