from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response, Security

from daip.api.common.contracts import EmptyRequest
from daip.api.common.dependencies import (
    COOKIE_NAME,
    ContainerDependency,
    PrincipalDependency,
    SessionDependency,
    console_cookie,
)
from daip.api.common.file_content import file_content_response
from daip.api.common.platform_access import authorize_console_route, console_access
from daip.application.files.inputs import ParsedFile
from daip.modules.files.public import (
    AclInfo,
    AclRequest,
    AuditInfo,
    FileAuditPage,
    FileAuditQuery,
    FileInfo,
    FilePage,
    FilePatch,
    FileQuery,
    FileStats,
    IssueAction,
    JobInfo,
    JobKind,
    PolicyInfo,
    PolicyRequest,
    ReconcileIssueInfo,
    ReferenceInfo,
    ReminderAction,
    ReminderInfo,
    RetentionPolicyInfo,
    RetentionPolicyPatch,
    RetentionPolicyRequest,
    TransferRequest,
    VersionRequest,
)
from daip.modules.identity.public import IdentityInfo
from daip.shared.errors import AppError

router = APIRouter(prefix='/api/files', tags=['files'])


@router.post('', status_code=201, openapi_extra={'x-transport-policy': 'binary_file'})
@console_access(any_permissions=('platform:knowledge:import', 'platform:developer:grant', 'ai:storage:maintain'))
async def upload(
    request: Request,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    filename: Annotated[str, Query(min_length=1, max_length=255)],
) -> FileInfo:
    return await container.file_commands.upload(principal, filename=filename, content=await request.body())


@router.get('')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def files(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    filters: Annotated[FileQuery, Query()],
) -> FilePage:
    return await container.files.queries.list_files(session, principal, filters)


@router.get('/stats')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def stats(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    filters: Annotated[FileQuery, Query()],
) -> FileStats:
    return await container.files.queries.stats(session, principal, filters)


@router.get('/users')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def users(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    search: Annotated[str, Query(max_length=80)] = '',
) -> list[IdentityInfo]:
    return await container.files.queries.users(session, principal, search=search)


@router.get('/policy')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def policy(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> PolicyInfo:
    return await container.files.lifecycle.policy(session, principal)


@router.patch('/policy')
@console_access(permission='ai:storage:configure')
async def update_policy(
    body: PolicyRequest, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> PolicyInfo:
    async with session.begin():
        return await container.files.lifecycle.set_policy(session, principal, body)


@router.get('/policies')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def policies(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[RetentionPolicyInfo]:
    return await container.files.lifecycle.retention_policies(session, principal)


@router.post('/policies', status_code=201)
@console_access(permission='ai:storage:configure')
async def create_policy(
    body: RetentionPolicyRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> RetentionPolicyInfo:
    async with session.begin():
        return await container.files.lifecycle.set_retention(session, principal, body)


@router.patch('/policies/{resource_type}')
@console_access(permission='ai:storage:configure')
async def patch_policy(
    resource_type: Annotated[str, Path(min_length=1, max_length=32, pattern=r'^[a-z][a-z0-9_]*$')],
    body: RetentionPolicyPatch,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> RetentionPolicyInfo:
    async with session.begin():
        return await container.files.lifecycle.set_retention(
            session,
            principal,
            RetentionPolicyRequest(resource_type=resource_type, **body.model_dump(exclude={'expected_version'})),
            expected_version=body.expected_version,
        )


@router.delete('/policies/{resource_type}', status_code=204)
@console_access(permission='ai:storage:configure')
async def delete_policy(
    resource_type: Annotated[str, Path(min_length=1, max_length=32, pattern=r'^[a-z][a-z0-9_]*$')],
    body: VersionRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> Response:
    async with session.begin():
        await container.files.lifecycle.set_retention(
            session,
            principal,
            RetentionPolicyRequest(resource_type=resource_type, retention_days=1),
            expected_version=body.expected_version,
            remove=True,
        )
    return Response(status_code=204)


@router.get('/jobs')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def jobs(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[JobInfo]:
    return await container.files.queries.jobs(session, principal)


@router.post('/jobs/{kind}')
@console_access(permission='ai:storage:maintain')
async def run_job(
    kind: JobKind, container: ContainerDependency, principal: PrincipalDependency, _body: EmptyRequest
) -> JobInfo:
    return await container.file_jobs.run(principal, kind)


@router.get('/reminders')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def reminders(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[ReminderInfo]:
    return await container.files.lifecycle.reminders(session, principal)


@router.post('/reminders/{reminder_id}/read')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def read_reminder(
    reminder_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    _body: EmptyRequest,
) -> ReminderInfo:
    async with session.begin():
        return await container.files.lifecycle.read_reminder(session, principal, reminder_id)


@router.get('/reconcile/issues')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def issues(
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    status: Literal['open', 'resolved', 'ignored', 'quarantined'] = 'open',
) -> list[ReconcileIssueInfo]:
    return await container.files.queries.issues(session, principal, status=status)


@router.get('/reconcile/stats')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def issue_stats(
    container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> dict[str, int]:
    return await container.files.queries.issue_stats(session, principal)


@router.post('/reconcile/issues/{issue_id}/actions')
@console_access(permission='ai:storage:maintain')
async def issue_action(
    issue_id: UUID, body: IssueAction, container: ContainerDependency, principal: PrincipalDependency
) -> ReconcileIssueInfo:
    return await container.file_jobs.issue_action(principal, issue_id, body)


@router.get('/{file_id}')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def get(
    file_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> FileInfo:
    return await container.files.get(session, principal, file_id)


@router.get('/{file_id}/download', dependencies=[Security(console_cookie)])
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def download(
    file_id: UUID,
    request: Request,
    container: ContainerDependency,
    session: SessionDependency,
) -> Response:
    principal = None
    try:
        principal = await container.identity.authenticate(session, request.cookies.get(COOKIE_NAME))
        authorize_console_route(request, principal)
        info, content = await container.file_queries.read(principal, file_id)
    except AppError as error:
        async with container.database.sessions.begin() as audit_session:
            await container.files.record_access(
                audit_session,
                principal,
                file_id,
                outcome='denied',
                bytes_sent=0,
                range_header=request.headers.get('range'),
                error_code=error.code,
            )
        raise
    return await file_content_response(request, container, principal, info, content)


@router.patch('/{file_id}')
@console_access(permission='ai:storage:maintain')
async def patch(
    file_id: UUID,
    body: FilePatch,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> FileInfo:
    async with session.begin():
        return await container.files.patch(session, principal, file_id, body)


@router.get('/{file_id}/acl')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def acl(
    file_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> AclInfo:
    return await container.files.acl(session, principal, file_id)


@router.patch('/{file_id}/acl')
@console_access(permission='ai:storage:acl')
async def update_acl(
    file_id: UUID,
    body: AclRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> AclInfo:
    async with session.begin():
        return await container.files.set_acl(session, principal, file_id, body)


@router.post('/{file_id}/transfer')
@console_access(permission='ai:storage:transfer')
async def transfer(
    file_id: UUID,
    body: TransferRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> FileInfo:
    async with session.begin():
        return await container.files.transfer(session, principal, file_id, body)


@router.delete('/{file_id}')
@console_access(permission='ai:storage:delete')
async def remove(
    file_id: UUID,
    body: VersionRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> FileInfo:
    return await container.file_commands.remove(principal, file_id, body.expected_version)


@router.post('/{file_id}/restore')
@console_access(permission='ai:storage:maintain')
async def restore(
    file_id: UUID,
    body: VersionRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> FileInfo:
    return await container.file_commands.remove(principal, file_id, body.expected_version, restore=True)


@router.post('/{file_id}/purge')
@console_access(permission='ai:storage:delete')
async def purge(
    file_id: UUID, body: VersionRequest, container: ContainerDependency, principal: PrincipalDependency
) -> FileInfo:
    return await container.file_jobs.purge(principal, file_id, body.expected_version)


@router.post('/{file_id}/extend')
@console_access(permission='ai:storage:maintain')
async def extend(
    file_id: UUID,
    body: ReminderAction,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> FileInfo:
    async with session.begin():
        return await container.files.lifecycle.extend(session, principal, file_id, body)


@router.post('/{file_id}/dispose-expired')
@console_access(permission='ai:storage:delete')
async def dispose(
    file_id: UUID,
    body: VersionRequest,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
) -> FileInfo:
    async with session.begin():
        return await container.files.lifecycle.dispose_expired(session, principal, file_id, body.expected_version)


@router.get('/{file_id}/references')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def references(
    file_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[ReferenceInfo]:
    return await container.files.references.list(session, principal, file_id)


@router.get('/{file_id}/audit')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def audits(
    file_id: UUID, container: ContainerDependency, principal: PrincipalDependency, session: SessionDependency
) -> list[AuditInfo]:
    return await container.files.queries.audits(session, principal, file_id)


@router.post('/{file_id}/parse')
@console_access(permission='ai:storage:parse')
async def parse(
    file_id: UUID, container: ContainerDependency, principal: PrincipalDependency, _body: EmptyRequest
) -> ParsedFile:
    return await container.file_inputs.parse(principal, file_id)


@router.get('/{file_id}/audit/page')
@console_access(
    any_permissions=('platform:chat:read', 'platform:knowledge:read', 'platform:developer:read', 'ai:storage:read')
)
async def audit_page(
    file_id: UUID,
    container: ContainerDependency,
    principal: PrincipalDependency,
    session: SessionDependency,
    filters: Annotated[FileAuditQuery, Query()],
) -> FileAuditPage:
    return await container.files.queries.audit_page(session, principal, file_id, filters)
