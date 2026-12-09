from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer

from daip.api.common.dependencies import ContainerDependency
from daip.api.inference.admission import admit
from daip.api.inference.responses import EmbeddingResponse
from daip.api.inference.schemas import EmbeddingBody
from daip.api.inference.streaming import known_usage, wait_result
from daip.modules.models.public import ModelMessage

router = APIRouter(prefix='/v1', tags=['inference'], dependencies=[Depends(HTTPBearer(auto_error=False))])


@router.post(
    '/embeddings', responses={200: {'model': EmbeddingResponse}}, openapi_extra={'x-required-scopes': ['models:invoke']}
)
async def embeddings(body: EmbeddingBody, request: Request, container: ContainerDependency) -> JSONResponse:
    values = [body.input] if isinstance(body.input, str) else body.input
    run, owner_id, token = await admit(
        container,
        request,
        'embedding',
        tuple(ModelMessage('user', value) for value in values),
        body,
        body.model_dump(include={'dimensions', 'user'}, exclude_none=True),
    )
    result = await wait_result(container, request, run, owner_id, token, scope='models:invoke')
    return JSONResponse(
        {'object': 'list', 'model': str(body.model), **(result.result or {}), 'usage': known_usage(result)}
    )
