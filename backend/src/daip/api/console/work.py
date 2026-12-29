"""Owned workspace tasks, durable execution and managed-file transport."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import StreamingResponse

from daip.api.common.dependencies import COOKIE_NAME, ContainerDependency, PrincipalDependency, SessionDependency
from daip.api.common.file_content import file_content_response
from daip.api.common.platform_access import console_access
from daip.api.common.run_polling import console_run_events
from daip.modules.agents.public import AgentSummary
from daip.modules.work.public import (
    AddMember,
    AgentTurn,
    CreateAgentTask,
    TaskDetail,
    TaskPage,
    TaskProgress,
    UpdateAgentTask,
    UpgradeMember,
    WorkOptions,
    WorkStepInfo,
)
from daip.runtime.contracts import RunSnapshot
from daip.shared.errors import AppError
from daip.shared.platform_permissions import require_capability

router = APIRouter(prefix='/api/work', tags=['work'])
PositiveDecimalQuery = Annotated[str, Query(pattern=r'^[1-9][0-9]{0,9}$')]
PageSizeQuery = Annotated[str, Query(pattern=r'^(?:[1-9][0-9]?|100)$')]
PREVIEW_MIMES = frozenset(
    {'application/pdf', 'image/png', 'image/jpeg', 'image/webp', 'text/plain', 'text/markdown', 'text/csv'}
)


@router.get('/options')
@console_access('work:read')
async def options(container: ContainerDependency, principal: PrincipalDependency) -> WorkOptions:
    require_capability(principal, 'work', 'read')
    return await container.work_agent.options(principal)


@router.get('/agents/available', deprecated=True)
@console_access('work:read')
async def available(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    task_id: UUID | None = None,
) -> list[AgentSummary]:
    return await container.work_runs.available(session, principal, task_id)


@router.get('/tasks')
@console_access('work:read')
async def tasks(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    page: PositiveDecimalQuery = '1',
    page_size: PageSizeQuery = '20',
    search: str = '',
    status: Literal['active', 'completed', 'archived'] | None = None,
    include_archived: bool = True,
) -> TaskPage:
    return await container.work_tasks.list(
        session,
        principal,
        page=int(page),
        page_size=int(page_size),
        search=search,
        status=status,
        include_archived=include_archived,
    )


@router.post('/tasks', status_code=201)
@console_access('work:create')
async def create(body: CreateAgentTask, container: ContainerDependency, principal: PrincipalDependency) -> TaskDetail:
    require_capability(principal, 'work', 'create')
    return await container.work_agent.create(principal, body)


@router.get('/tasks/{task_id}')
@console_access('work:read')
async def detail(
    task_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> TaskDetail:
    return await container.work_tasks.detail(session, principal, task_id)


@router.patch('/tasks/{task_id}')
@console_access('work:update')
async def update(
    task_id: UUID, body: UpdateAgentTask, container: ContainerDependency, principal: PrincipalDependency
) -> TaskDetail:
    require_capability(principal, 'work', 'update')
    return await container.work_agent.update(principal, task_id, body)


@router.delete('/tasks/{task_id}', status_code=204)
@console_access('work:delete')
async def remove(
    task_id: UUID,
    expected_version: PositiveDecimalQuery,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> Response:
    async with session.begin():
        task = await container.work.require(session, principal, task_id)
        if task.mode == 'legacy':
            await container.work_runs.remove(session, principal, task_id, int(expected_version))
        else:
            await container.work_agent.remove(session, principal, task_id, int(expected_version))
    return Response(status_code=204)


async def legacy_read_only(
    task_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> None:
    await container.work.require(session, principal, task_id)
    raise AppError('work_legacy_read_only', '历史成员任务只读，请新建任务继续处理', 409)


@router.post('/tasks/{task_id}/members', deprecated=True)
@console_access('work:update')
async def add_member(
    task_id: UUID,
    body: AddMember,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> TaskDetail:
    await legacy_read_only(task_id, container, principal, session)
    raise AssertionError('unreachable')


@router.patch('/tasks/{task_id}/members/{agent_id}', deprecated=True)
@console_access('work:update')
async def upgrade_member(
    task_id: UUID,
    agent_id: UUID,
    body: UpgradeMember,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> TaskDetail:
    await legacy_read_only(task_id, container, principal, session)
    raise AssertionError('unreachable')


@router.delete('/tasks/{task_id}/members/{agent_id}', deprecated=True)
@console_access('work:update')
async def remove_member(
    task_id: UUID,
    agent_id: UUID,
    expected_version: PositiveDecimalQuery,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> TaskDetail:
    await legacy_read_only(task_id, container, principal, session)
    raise AssertionError('unreachable')


@router.post('/tasks/{task_id}/files', status_code=201, openapi_extra={'x-transport-policy': 'binary_file'})
@console_access('work:use')
async def upload(
    task_id: UUID,
    request: Request,
    container: ContainerDependency,
    principal: PrincipalDependency,
    filename: Annotated[str, Query(min_length=1, max_length=255)],
    request_id: UUID | None = None,
) -> TaskDetail:
    require_capability(principal, 'work', 'use')
    return await container.work_agent.upload(principal, task_id, filename, await request.body(), request_id=request_id)


@router.delete('/tasks/{task_id}/inputs/{file_id}')
@console_access('work:update')
async def detach_input(
    task_id: UUID,
    file_id: UUID,
    expected_version: PositiveDecimalQuery,
    container: ContainerDependency,
    principal: PrincipalDependency,
) -> TaskDetail:
    require_capability(principal, 'work', 'update')
    return await container.work_agent.detach_input(principal, task_id, file_id, int(expected_version))


@router.get('/tasks/{task_id}/inputs/{file_id}/download')
@console_access('work:read')
async def input_download(
    task_id: UUID, file_id: UUID, request: Request, container: ContainerDependency, principal: PrincipalDependency
) -> Response:
    require_capability(principal, 'work', 'read')
    info, content = await container.work_agent.download_input(principal, task_id, file_id)
    return await file_content_response(request, container, principal, info, content)


@router.get('/tasks/{task_id}/artifacts/{artifact_id}/download')
@console_access('work:read')
async def artifact_download(
    task_id: UUID, artifact_id: UUID, request: Request, container: ContainerDependency, principal: PrincipalDependency
) -> Response:
    require_capability(principal, 'work', 'read')
    info, content = await container.work_agent.download_artifact(principal, task_id, artifact_id)
    return await file_content_response(request, container, principal, info, content)


@router.get('/tasks/{task_id}/artifacts/{artifact_id}/preview')
@console_access('work:read')
async def artifact_preview(
    task_id: UUID, artifact_id: UUID, request: Request, container: ContainerDependency, principal: PrincipalDependency
) -> Response:
    require_capability(principal, 'work', 'read')
    info, content = await container.work_agent.download_artifact(principal, task_id, artifact_id, preview=True)
    if info.mime not in PREVIEW_MIMES:
        raise AppError('work_preview_unavailable', '此成果暂不支持预览，请下载查看', 415)
    response = await file_content_response(request, container, principal, info, content)
    response.headers['Content-Type'] = info.mime + ('; charset=utf-8' if info.mime.startswith('text/') else '')
    response.headers['Content-Disposition'] = 'inline'
    return response


@router.post('/tasks/{task_id}/runs', status_code=202)
@console_access('work:use')
async def admit(
    task_id: UUID, body: AgentTurn, container: ContainerDependency, principal: PrincipalDependency
) -> RunSnapshot:
    require_capability(principal, 'work', 'use')
    return await container.work_agent.admit(principal, task_id, body)


@router.get('/tasks/{task_id}/runs/{run_id}')
@console_access('work:read')
async def snapshot(
    task_id: UUID,
    run_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> RunSnapshot:
    task = await container.work.require(session, principal, task_id)
    if task.mode == 'legacy':
        return await container.work_runs.snapshot(session, principal, task_id, run_id)
    return await container.work_agent.snapshot(session, principal, task_id, run_id)


@router.post('/tasks/{task_id}/runs/{run_id}/cancel')
@console_access('work:read')
async def cancel(
    task_id: UUID,
    run_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> RunSnapshot:
    return await container.work_tasks.cancel(session, principal, task_id, run_id)


@router.get('/tasks/{task_id}/runs/{run_id}/steps')
@console_access('work:read')
async def history_steps(
    task_id: UUID,
    run_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    before: UUID | None = None,
) -> list[WorkStepInfo]:
    return await container.work_agent.history_steps(session, principal, task_id, run_id, before)


@router.get('/tasks/{task_id}/runs/{run_id}/progress')
@console_access('work:read')
async def progress(
    task_id: UUID,
    run_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> TaskProgress | None:
    return await container.work_agent.progress(session, principal, task_id, run_id)


@router.get('/tasks/{task_id}/runs/{run_id}/events')
@console_access('work:read')
async def events(
    task_id: UUID, run_id: UUID, request: Request, container: ContainerDependency, principal: PrincipalDependency
) -> StreamingResponse:
    async with container.database.sessions() as session:
        task = await container.work.require(session, principal, task_id)
        if task.mode == 'legacy':
            await container.work_runs.snapshot(session, principal, task_id, run_id)
        else:
            await container.work_agent.snapshot_in(session, principal, task_id, run_id)

    async def read() -> RunSnapshot:
        async with container.database.sessions.begin() as session:
            current = await container.identity.authenticate(session, request.cookies.get(COOKIE_NAME), lock=True)
            require_capability(current, 'work', 'read')
            if task.mode == 'legacy':
                return await container.work_runs.snapshot(session, current, task_id, run_id)
            return await container.work_agent.snapshot_in(session, current, task_id, run_id)

    return console_run_events(request, read)
