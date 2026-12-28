"""Only explicitly linked employee numbers can sign in. Roles stay local."""

from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from daip.modules.identity.admin_orm import IdentityDepartment
from daip.modules.identity.orm import IdentitySession, IdentityUser
from daip.modules.identity.sso_orm import SsoEmployee, SsoPolicy, SsoSyncRun
from daip.modules.identity.sso_protocol import SsoConfig
from daip.shared.errors import AppError

RUN_LEASE = timedelta(minutes=4)


class PolicyChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(ge=1)
    mode: Literal['local', 'mixed', 'sso']
    auto_sync: bool


class BindingChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(ge=1)
    uid: str = Field(pattern=r'^[a-zA-Z0-9_.@-]{1,50}$')
    user_id: UUID | None
    allow_password: bool = False


async def policy_row(session: AsyncSession, *, write: bool = False) -> SsoPolicy:
    row = await session.get(SsoPolicy, 1, with_for_update={'read': not write}, populate_existing=True)
    if row is None:
        raise AppError('sso_policy_missing', '请先完成统一认证数据库迁移', 503)
    return row


def running(policy: SsoPolicy, now: datetime) -> bool:
    return policy.started_at is not None and policy.finished_at is None and now - policy.started_at < RUN_LEASE


def _conflict() -> AppError:
    return AppError('version_conflict', '记录已变更，请刷新后重试', 409)


def apply_identity(user: IdentityUser, employee: SsoEmployee) -> None:
    user.display_name = employee.name
    user.department_id = employee.department_id
    if not employee.active:
        user.is_active = False
    user.updated_at = datetime.now(timezone.utc)
    user.version += 1


class SsoAdministration:
    def __init__(self, config: SsoConfig) -> None:
        self.config = config

    async def mode(self, session: AsyncSession) -> str:
        return 'local' if self.config.force_local else (await policy_row(session)).mode

    async def require_enabled(self, session: AsyncSession) -> None:
        if await self.mode(session) == 'local' or not self.config.ready:
            raise AppError('sso_disabled', '综管登录尚未启用', 409)

    async def overview(self, session: AsyncSession) -> dict[str, Any]:
        policy = await policy_row(session)
        runs = await session.scalars(select(SsoSyncRun).order_by(SsoSyncRun.started_at.desc()).limit(10))
        return {
            'mode': policy.mode,
            'auto_sync': policy.auto_sync,
            'version': policy.version,
            'ready': self.config.ready,
            'sync_ready': self.config.sync_ready,
            'force_local': self.config.force_local,
            'callback': self.config.callback if self.config.origin else '',
            'pending': policy.pending,
            'running': running(policy, datetime.now(timezone.utc)),
            'history': [
                {
                    'started_at': r.started_at,
                    'finished_at': r.finished_at,
                    'manual': r.manual,
                    'full': r.full,
                    'people': r.people,
                    'organizations': r.organizations,
                    'error': r.error,
                }
                for r in runs
            ],
        }

    async def configure(self, session: AsyncSession, body: PolicyChange, *, via_sso: bool) -> None:
        policy = await policy_row(session, write=True)
        if policy.version != body.expected_version:
            raise _conflict()
        if body.mode != 'local' and (not self.config.ready or self.config.force_local):
            raise AppError('sso_not_ready', '请先完成综管认证部署配置并关闭应急模式', 409)
        if body.auto_sync and not self.config.sync_ready:
            raise AppError('idm_not_ready', '请先配置组织同步服务', 409)
        if policy.mode != body.mode:
            if body.mode == 'sso' and not via_sso:
                raise AppError(
                    'sso_proof_required', '请先通过混合模式使用综管登录当前管理员账号，再切换到仅综管登录', 409
                )
            if body.mode == 'local':
                await session.execute(delete(IdentitySession).where(IdentitySession.via_sso.is_(True)))
            else:
                revoke = delete(IdentitySession).where(IdentitySession.via_sso.is_(False))
                if body.mode == 'mixed':
                    revoke = revoke.where(
                        IdentitySession.user_id.in_(
                            select(SsoEmployee.user_id).where(SsoEmployee.allow_password.is_(False))
                        )
                    )
                await session.execute(revoke)
        policy.version += 1
        policy.mode = body.mode
        policy.auto_sync = body.auto_sync

    async def request_sync(self, session: AsyncSession) -> None:
        if not self.config.sync_ready:
            raise AppError('idm_not_ready', '请先配置组织同步服务', 409)
        policy = await policy_row(session, write=True)
        if policy.pending or running(policy, datetime.now(timezone.utc)):
            raise AppError('sync_busy', '已有同步任务，请稍后刷新', 409)
        policy.pending = True

    async def directory(self, session: AsyncSession, search: str, page: int) -> dict[str, Any]:
        query = (
            select(SsoEmployee, IdentityUser.username, IdentityDepartment.name)
            .outerjoin(IdentityUser, SsoEmployee.user_id == IdentityUser.id)
            .outerjoin(IdentityDepartment, SsoEmployee.department_id == IdentityDepartment.id)
        )
        if search.strip():
            query = query.where(
                or_(
                    *(
                        col.icontains(search.strip(), autoescape=True)
                        for col in (SsoEmployee.uid, SsoEmployee.name, IdentityUser.username, IdentityDepartment.name)
                    )
                )
            )
        total = await session.scalar(select(func.count()).select_from(query.subquery()))
        rows = await session.execute(
            query.order_by(SsoEmployee.sort_order, SsoEmployee.uid).offset((page - 1) * 20).limit(20)
        )
        return {
            'total': total or 0,
            'items': [
                {
                    'uid': p.uid,
                    'name': p.name,
                    'active': p.active,
                    'version': p.version,
                    'department': department,
                    'user_id': p.user_id,
                    'username': username,
                    'allow_password': p.allow_password,
                }
                for p, username, department in rows
            ],
        }

    async def bind(self, session: AsyncSession, body: BindingChange) -> UUID:
        policy = await policy_row(session, write=True)
        employee = await session.get(SsoEmployee, body.uid, with_for_update=True)
        if employee is None or employee.version != body.expected_version:
            raise _conflict()
        user_id = body.user_id or employee.user_id
        if not user_id or (employee.user_id and body.user_id and employee.user_id != body.user_id):
            raise AppError('sso_conflict', '请先解除原绑定', 409)
        user = await session.get(IdentityUser, user_id, with_for_update=True)
        if user is None:
            raise _conflict()
        if body.user_id:
            if not employee.active or user.deleted_at or not user.is_active:
                raise AppError('sso_inactive', '只能绑定已启用的人员和账号', 409)
            if not employee.user_id and await session.scalar(
                select(SsoEmployee.uid).where(SsoEmployee.user_id == user.id)
            ):
                raise AppError('sso_conflict', '该 DAIP 账号已绑定其他工号', 409)
            if user.is_admin and not body.allow_password and policy.mode != 'sso':
                raise AppError('sso_admin_recovery', '混合模式下请保留超级管理员的本地登录能力', 409)
            if employee.user_id is None:
                apply_identity(user, employee)
        elif user.is_admin and policy.mode == 'sso':
            raise AppError('sso_admin_recovery', '请先切换为混合模式，再解除管理员绑定', 409)
        employee.user_id = body.user_id
        employee.allow_password = bool(body.user_id and body.allow_password)
        employee.version += 1
        await session.execute(delete(IdentitySession).where(IdentitySession.user_id == user.id))
        return user.id
