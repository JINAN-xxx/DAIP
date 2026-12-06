from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field

from zhiheng.api.common.auth import bearer
from zhiheng.api.common.dependencies import ContainerDependency

router = APIRouter(prefix='/v1', tags=['inference'], dependencies=[Depends(HTTPBearer(auto_error=False))])


class ListedModel(BaseModel):
    id: UUID = Field(description='平台模型 UUID，作为推理请求的 model 字段。')
    object: Literal['model']
    created: Literal[0] = Field(description='兼容模型目录格式的时间字段，固定为 0。')
    owned_by: Literal['zhiheng'] = Field(description='模型目录中的提供方标识。')


class ModelCatalogResponse(BaseModel):
    object: Literal['list']
    data: list[ListedModel] = Field(description='此密钥获准直接调用的模型列表。')


@router.get(
    '/models',
    response_model=None,
    responses={200: {'model': ModelCatalogResponse}},
    openapi_extra={'x-required-scopes': ['models:invoke']},
)
async def models(request: Request, container: ContainerDependency) -> dict[str, object]:
    token = bearer(request)
    await container.database.require_schema()
    async with container.database.sessions() as session:
        identity = await container.keys.authenticate(session, token)
        await container.keys.authorize_identity(session, identity, [], scope='models:invoke')
        key = await container.keys.info_for_identity(session, identity)
        rows = await container.models.catalog.list(session)
        visible = []
        for row in rows:
            if row.id not in key.model_ids:
                continue
            visible.append({'id': str(row.id), 'object': 'model', 'created': 0, 'owned_by': 'zhiheng'})
        return {'object': 'list', 'data': visible}
