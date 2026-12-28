"""Transactional directory import and a single cluster-wide V5 scheduler."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import delete, select

from daip.modules.identity.admin_orm import IdentityDepartment, utcnow
from daip.modules.identity.idm_source import Directory, fetch_directory
from daip.modules.identity.orm import IdentitySession, IdentityUser
from daip.modules.identity.sso_orm import SsoEmployee, SsoPolicy, SsoSyncRun
from daip.modules.identity.sso_policy import apply_identity, policy_row, running
from daip.shared.errors import AppError

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from daip.infrastructure.database import Database
    from daip.modules.identity.sso_protocol import SsoConfig

BEIJING = timezone(timedelta(hours=8))
START_HOUR = 5
NIGHT_HOUR = 22
INTERVAL = timedelta(minutes=10)


def next_batch(policy: SsoPolicy, now: datetime) -> str | None:
    if running(policy, now):
        return None
    if policy.pending or (policy.started_at and not policy.finished_at):
        return 'full'
    if not policy.auto_sync:
        return None
    if policy.finished_at and now - policy.finished_at < INTERVAL:
        return None
    if not policy.cursor_at:
        return 'full'
    local = now.astimezone(BEIJING)
    if START_HOUR <= local.hour < NIGHT_HOUR:
        return 'incremental'
    night = local.replace(hour=NIGHT_HOUR, minute=0, second=0, microsecond=0)
    if local.hour < START_HOUR:
        night -= timedelta(days=1)
    return 'full' if policy.full_at is None or policy.full_at < night else None


def _validate_tree(departments: dict[str, IdentityDepartment]) -> None:
    parents = {d.id: d.parent_id for d in departments.values()}
    done: set[UUID] = set()
    for item in parents:
        path: set[UUID] = set()
        current: UUID | None = item
        while current is not None and current not in done:
            if current in path:
                raise AppError('idm_cycle', '综管部门上下级关系存在循环，未应用本批次', 409)
            path.add(current)
            current = parents.get(current)
        done.update(path)


async def _organizations(session: 'AsyncSession', directory: Directory) -> dict[str, IdentityDepartment]:
    orgs, _ = directory
    existing = await session.scalars(
        select(IdentityDepartment)
        .where(IdentityDepartment.idm_id.is_not(None))
        .order_by(IdentityDepartment.id)
        .with_for_update()
    )
    departments = {d.idm_id: d for d in existing if d.idm_id}
    for org in orgs:
        if org.key not in departments:
            department = IdentityDepartment(idm_id=org.key, name=org.name)
            departments[org.key] = department
            session.add(department)
    await session.flush()
    for org in orgs:
        department = departments[org.key]
        parent = departments.get(org.parent or '')
        if not parent and org.parent not in (None, '', '0'):
            raise AppError('idm_parent_missing', '缺少上级组织，请确认同步范围并执行全量同步', 409)
        parent_id = parent.id if parent else None
        if (department.name, department.parent_id, department.sort_order, department.is_active) != (
            org.name,
            parent_id,
            org.order,
            org.active,
        ):
            department.name, department.parent_id, department.sort_order = org.name, parent_id, org.order
            department.is_active = org.active
            department.version += 1
            department.updated_at = utcnow()
    _validate_tree(departments)
    return departments


async def import_directory(session: 'AsyncSession', directory: Directory) -> None:
    organizations, people = directory
    if not organizations and not people:
        return
    departments = await _organizations(session, directory)
    # IDM returns logical deletions. Never infer a departure from a missing row.
    keys = [person.key for person in people]
    employees: dict[str, SsoEmployee] = {}
    linked: dict[UUID, IdentityUser] = {}
    for offset in range(0, len(keys), 5000):
        selected = SsoEmployee.uid.in_(keys[offset : offset + 5000])
        employees.update((e.uid, e) for e in await session.scalars(select(SsoEmployee).where(selected)))
        users = await session.scalars(
            select(IdentityUser)
            .join(SsoEmployee, SsoEmployee.user_id == IdentityUser.id)
            .where(IdentityUser.deleted_at.is_(None), selected)
            .order_by(IdentityUser.id)
            .with_for_update(of=IdentityUser)
        )
        linked.update((u.id, u) for u in users)
    revoked = []
    for person in people:
        department = departments.get(person.department or '')
        if not department and person.department and person.active:
            raise AppError('idm_org_missing', '人员所属部门缺失，请确认同步范围并执行全量同步', 409)
        department_id = department.id if department else None
        employee = employees.get(person.key)
        if employee is None:
            employee = SsoEmployee(uid=person.key, version=1)
            session.add(employee)
        elif (employee.name, employee.active, employee.department_id, employee.sort_order) != (
            person.name,
            person.active,
            department_id,
            person.order,
        ):
            employee.version += 1
        employee.name, employee.active = person.name, person.active
        employee.department_id, employee.sort_order = department_id, person.order
        user = linked.get(employee.user_id) if employee.user_id else None
        if not user:
            continue
        if (
            user.display_name != employee.name
            or user.department_id != department_id
            or (not employee.active and user.is_active)
        ):
            apply_identity(user, employee)
        if not employee.active:
            revoked.append(user.id)
    for offset in range(0, len(revoked), 5000):
        await session.execute(
            delete(IdentitySession).where(IdentitySession.user_id.in_(revoked[offset : offset + 5000]))
        )


@dataclass(frozen=True)
class Batch:
    id: UUID
    start: datetime
    since: str


class DirectorySync:
    def __init__(self, database: 'Database', config: 'SsoConfig') -> None:
        self.database, self.config = database, config
        self.fetch = fetch_directory

    async def _claim(self) -> Batch | None:
        async with self.database.sessions.begin() as session:
            policy = await policy_row(session, write=True)
            now = utcnow()
            kind = next_batch(policy, now)
            if kind is None:
                return None
            if policy.started_at and not policy.finished_at:
                previous = await session.scalar(select(SsoSyncRun).where(SsoSyncRun.started_at == policy.started_at))
                if previous:
                    previous.finished_at = now
                    previous.error = '上次同步中断，已重新调度'
            since = ''
            if kind == 'incremental' and policy.cursor_at:
                since = policy.cursor_at.astimezone(BEIJING).strftime('%Y%m%d%H%M%S')
            run = SsoSyncRun(started_at=now, full=not since, manual=policy.pending)
            session.add(run)
            policy.pending = False
            policy.started_at = now
            policy.finished_at = None
            await session.flush()
            return Batch(run.id, now, since)

    async def _finish(self, batch: Batch, directory: Directory | None, error: str | None = None) -> None:
        async with self.database.sessions.begin() as session:
            policy = await policy_row(session, write=True)
            run = await session.get(SsoSyncRun, batch.id)
            if not run or run.finished_at or policy.started_at != batch.start:
                return
            if directory is not None:
                await import_directory(session, directory)
                run.organizations, run.people = len(directory[0]), len(directory[1])
                policy.cursor_at = batch.start
                if run.full:
                    policy.full_at = batch.start
            run.error = error
            run.finished_at = policy.finished_at = utcnow()

    async def tick(self) -> None:
        if not self.config.sync_ready:
            return
        batch = await self._claim()
        if not batch:
            return
        try:
            directory = await self.fetch(self.config, batch.since)
            await self._finish(batch, directory)
        except AppError as exc:
            await self._finish(batch, None, exc.message)
        except Exception:
            await self._finish(batch, None, '同步未完成，本批次已回滚，请检查连接与数据格式')
            raise
