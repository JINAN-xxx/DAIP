from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from daip.api.common.dependencies import COOKIE_NAME, ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.platform_access import console_access
from daip.api.common.run_polling import console_run_events
from daip.runtime.contracts import RunSnapshot
from daip.runtime.runs import CHAT_RESULT_TYPES, WORK_RESULT_TYPES
from daip.shared.platform_permissions import has_capability

router = APIRouter(prefix='/api/runs', tags=['runs'])


class UnreadRunResult(BaseModel):
    resource_id: UUID
    run_id: UUID


class UnreadRunResults(BaseModel):
    chat: list[UnreadRunResult]
    work: list[UnreadRunResult]


class RunReadReceipt(BaseModel):
    model_config = ConfigDict(extra='forbid')

    run_ids: list[UUID] = Field(min_length=1, max_length=100)


@router.get('/unread')
@console_access()
async def unread_results(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> UnreadRunResults:
    chat = await container.chat.unread_results(session, principal.id) if has_capability(principal, 'chat') else []
    work = await container.work.unread_results(session, principal.id) if has_capability(principal, 'work') else []
    return UnreadRunResults(
        chat=[UnreadRunResult(resource_id=resource, run_id=run) for resource, run in chat],
        work=[UnreadRunResult(resource_id=resource, run_id=run) for resource, run in work],
    )


@router.post('/unread/read', status_code=204)
@console_access()
async def mark_results_read(
    body: RunReadReceipt, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> Response:
    resource_types = (
        *(CHAT_RESULT_TYPES if has_capability(principal, 'chat') else ()),
        *(WORK_RESULT_TYPES if has_capability(principal, 'work') else ()),
    )
    async with session.begin():
        await container.runs.mark_results_read(session, principal.id, body.run_ids, resource_types)
    return Response(status_code=204)


@router.get('/{run_id}')
@console_access()
async def run_snapshot(
    run_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> RunSnapshot:
    value = await container.runs.snapshot(session, run_id, principal.id)
    await container.run_content.authorize_read(session, principal, value)
    return value


@router.post('/{run_id}/cancel')
@console_access()
async def cancel_run(
    run_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> RunSnapshot:
    async with session.begin():
        value = await container.runs.snapshot(session, run_id, principal.id)
        await container.run_content.authorize_read(session, principal, value)
        return await container.admission.cancel(session, principal, run_id)


@router.get('/{run_id}/events')
@console_access()
async def events(
    run_id: UUID, request: Request, container: ContainerDependency, principal: PrincipalDependency
) -> StreamingResponse:
    async with container.database.sessions() as session:
        initial = await container.runs.snapshot(session, run_id, principal.id)
        await container.run_content.authorize_read(session, principal, initial)

    async def read() -> RunSnapshot:
        async with container.database.sessions.begin() as session:
            current = await container.identity.authenticate(session, request.cookies.get(COOKIE_NAME), lock=True)
            value = await container.runs.snapshot(session, run_id, current.id)
            await container.run_content.authorize_read(session, current, value)
            return value

    return console_run_events(request, read, closed_statuses=frozenset({403, 404, 409}))
