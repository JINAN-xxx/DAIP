import asyncio
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from daip.modules.identity.admin_orm import (
    IdentityDepartment,
    IdentityRole,
    IdentityUserRole,
)
from daip.modules.identity.builtin_roles import sync_builtin_role_membership
from daip.modules.identity.contracts import (
    IdentityDirectoryEntry,
    IdentityDirectoryPage,
    IdentityInfo,
    ResourceOwnerInfo,
)
from daip.modules.identity.orm import IdentitySession, IdentityUser
from daip.modules.identity.password_policy import validate_new_password
from daip.modules.identity.profile_contracts import PasswordChange, ProfileInfo, ProfilePatch
from daip.modules.identity.sso_orm import SsoEmployee
from daip.modules.identity.sso_policy import policy_row
from daip.shared.errors import AppError
from daip.shared.permission_policy import MEMBER_SCOPE_CODES, effective_permissions
from daip.shared.principal import Principal

MAX_DIRECTORY_PAGE_SIZE = 200
MAX_DIRECTORY_SEARCH_LENGTH = 200
MAX_RELATED_USERS = 101
PASSWORD_WORKERS = 2


class IdentityService:
    async def active_role_ids(self, session: AsyncSession, user_id: UUID) -> set[UUID]:
        rows = await session.scalars(
            select(IdentityRole.id)
            .join(IdentityUserRole)
            .where(IdentityUserRole.user_id == user_id, IdentityRole.is_active.is_(True))
        )
        return set(rows)

    async def active_role_options(self, session: AsyncSession, *, ids: set[UUID] | None = None) -> dict[UUID, str]:
        query = select(IdentityRole.id, IdentityRole.name).where(IdentityRole.is_active.is_(True))
        if ids is not None:
            query = query.where(IdentityRole.id.in_(ids))
        rows = await session.execute(query.order_by(IdentityRole.name, IdentityRole.id))
        return dict(rows.tuples().all())

    async def _profile_user(self, session: AsyncSession, user_id: UUID, *, lock: bool = False) -> IdentityUser:
        query = select(IdentityUser).where(IdentityUser.id == user_id)
        if lock:
            query = query.with_for_update()
        user = await session.scalar(query.execution_options(populate_existing=True))
        if user is None or not user.is_active or user.deleted_at is not None:
            raise AppError('unauthenticated', '登录状态已失效，请重新登录', 401)
        return user

    @staticmethod
    async def _managed(session: AsyncSession, user_id: UUID) -> bool:
        return (await session.scalar(select(SsoEmployee.user_id).where(SsoEmployee.user_id == user_id))) is not None

    async def profile(self, session: AsyncSession, *, user_id: UUID) -> ProfileInfo:
        user = await self._profile_user(session, user_id)
        department_name = (
            await session.scalar(select(IdentityDepartment.name).where(IdentityDepartment.id == user.department_id))
            if user.department_id is not None
            else None
        )
        roles = await session.scalars(
            select(IdentityRole.name)
            .join(IdentityUserRole)
            .where(IdentityUserRole.user_id == user.id)
            .order_by(IdentityRole.name, IdentityRole.id)
        )
        return ProfileInfo(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            email=user.email,
            phone=user.phone,
            is_admin=user.is_admin,
            department_name=department_name,
            directory_managed=await self._managed(session, user.id),
            roles=list(roles),
            created_at=user.created_at,
            version=user.version,
        )

    async def _profile_cas(
        self,
        session: AsyncSession,
        user: IdentityUser,
        *,
        expected_version: int,
        fields: dict[str, str],
    ) -> None:
        if user.version != expected_version:
            raise AppError('version_conflict', '资料已被其他操作修改，请刷新后重试', 409)
        changed = await session.scalar(
            update(IdentityUser)
            .where(IdentityUser.id == user.id, IdentityUser.version == expected_version)
            .values(**fields, version=expected_version + 1, updated_at=datetime.now(timezone.utc))
            .returning(IdentityUser.id)
            .execution_options(synchronize_session=False)
        )
        if changed is None:
            raise AppError('version_conflict', '资料已被其他操作修改，请刷新后重试', 409)

    async def update_profile(self, session: AsyncSession, *, user_id: UUID, body: ProfilePatch) -> ProfileInfo:
        user = await self._profile_user(session, user_id, lock=True)
        if (
            body.display_name is not None
            and body.display_name != user.display_name
            and await self._managed(session, user.id)
        ):
            raise AppError('idm_managed', '显示名称由综管同步维护', 409)
        await self._profile_cas(
            session,
            user,
            expected_version=body.expected_version,
            fields=body.model_dump(exclude_unset=True, exclude={'expected_version'}),
        )
        return await self.profile(session, user_id=user_id)

    async def change_password(self, session: AsyncSession, *, user_id: UUID, body: PasswordChange) -> None:
        user = await self._profile_user(session, user_id)
        if user.version != body.expected_version:
            raise AppError('version_conflict', '资料已被其他操作修改，请刷新后重试', 409)
        encoded = user.password_hash
        current_password = body.current_password.get_secret_value()
        new_password = body.new_password.get_secret_value()
        try:
            async with self._password_slots:
                await asyncio.to_thread(self._hasher.verify, encoded, current_password)
        except (VerificationError, InvalidHashError) as exc:
            raise AppError('invalid_current_password', '当前密码错误', 400) from exc
        if new_password == current_password:
            raise AppError('unchanged_password', '新密码不能与当前密码相同', 400)
        # Both expensive Argon2 operations finish before taking the user lock.
        password_hash = await self.hash_password(new_password, username=user.username)
        user = await self._profile_user(session, user_id, lock=True)
        if user.password_hash != encoded:
            raise AppError('version_conflict', '登录凭据已被其他操作修改，请刷新后重试', 409)
        await self._profile_cas(
            session,
            user,
            expected_version=body.expected_version,
            fields={'password_hash': password_hash},
        )
        await session.execute(delete(IdentitySession).where(IdentitySession.user_id == user_id))

    async def related_users(
        self, session: AsyncSession, user_ids: tuple[UUID, ...], *, include_deleted: bool = False
    ) -> list[IdentityDirectoryEntry]:
        """Minimal labels for already-authorized relationships; never a directory search."""
        if not user_ids:
            return []
        if len(user_ids) > MAX_RELATED_USERS:
            raise ValueError('Too many related identities')
        query = select(IdentityUser).where(IdentityUser.id.in_(user_ids))
        if not include_deleted:
            query = query.where(IdentityUser.deleted_at.is_(None))
        rows = await session.scalars(query)
        return [IdentityDirectoryEntry.model_validate(row, from_attributes=True) for row in rows]

    async def related_user_names(self, session: AsyncSession, user_ids: tuple[UUID, ...]) -> dict[UUID, str]:
        names: dict[UUID, str] = {}
        for offset in range(0, len(user_ids), MAX_RELATED_USERS):
            users = await self.related_users(session, user_ids[offset : offset + MAX_RELATED_USERS])
            names.update((user.id, user.display_name.strip() or user.username) for user in users)
        return names

    async def directory(
        self, session: AsyncSession, principal: Principal | None = None, *, search: str = ''
    ) -> list[IdentityInfo]:
        query = select(IdentityUser).where(IdentityUser.is_active.is_(True), IdentityUser.deleted_at.is_(None))
        if principal is not None:
            scope = await self.managed_member_scope(session, principal)
            if scope is not None:
                query = query.where(IdentityUser.department_id.in_(scope), IdentityUser.is_admin.is_(False))
        if search:
            escaped = search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            query = query.where(IdentityUser.username.ilike(f'%{escaped}%', escape='\\'))
        return [
            IdentityInfo(id=row.id, username=row.username)
            for row in await session.scalars(query.order_by(IdentityUser.username).limit(100))
        ]

    async def directory_page(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        search: str = '',
        page: int = 1,
        page_size: int = 20,
    ) -> IdentityDirectoryPage:
        """Include inactive and never-used accounts without exposing profile or credential fields."""
        principal.require_permission('ai:credits:read')
        if page < 1 or not 1 <= page_size <= MAX_DIRECTORY_PAGE_SIZE:
            raise AppError('invalid_pagination', '分页参数无效', 422)
        if len(search) > MAX_DIRECTORY_SEARCH_LENGTH or '\x00' in search:
            raise AppError('invalid_identity_search', '用户搜索条件无效', 422)
        query = select(IdentityUser).where(IdentityUser.deleted_at.is_(None))
        if search:
            escaped = search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            pattern = f'%{escaped}%'
            query = query.where(
                or_(
                    IdentityUser.username.ilike(pattern, escape='\\'),
                    IdentityUser.display_name.ilike(pattern, escape='\\'),
                )
            )
        total = await session.scalar(select(func.count()).select_from(query.subquery()))
        rows = await session.scalars(
            query.order_by(IdentityUser.username, IdentityUser.id).offset((page - 1) * page_size).limit(page_size)
        )
        return IdentityDirectoryPage(
            items=[IdentityDirectoryEntry.model_validate(row, from_attributes=True) for row in rows],
            total=total or 0,
            page=page,
            page_size=page_size,
        )

    async def directory_user(
        self,
        session: AsyncSession,
        principal: Principal,
        user_id: UUID,
        *,
        require_active: bool = False,
        lock: bool = False,
    ) -> IdentityDirectoryEntry:
        principal.require_permission('ai:credits:read')
        query = select(IdentityUser).where(IdentityUser.id == user_id, IdentityUser.deleted_at.is_(None))
        if lock:
            query = query.with_for_update(read=True)
        user = await session.scalar(query.execution_options(populate_existing=True))
        if user is None:
            raise AppError('credit_user_not_found', '积分账户用户不存在', 404)
        if require_active and not user.is_active:
            raise AppError('credit_user_inactive', '用户已停用，不能继续发放积分', 409)
        return IdentityDirectoryEntry.model_validate(user, from_attributes=True)

    async def matching_user_ids(
        self, session: AsyncSession, *, search: str, include_display_name: bool = False
    ) -> tuple[UUID, ...]:
        """Complete identity name matches for business filtering, including inactive historical owners."""
        escaped = search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        pattern = f'%{escaped}%'
        fields = (
            (IdentityUser.username, IdentityUser.display_name) if include_display_name else (IdentityUser.username,)
        )
        matches = or_(*(field.ilike(pattern, escape='\\') for field in fields))
        return tuple(await session.scalars(select(IdentityUser.id).where(matches).order_by(IdentityUser.id)))

    async def resource_owner(self, session: AsyncSession, user_id: UUID, *, lock: bool = False) -> ResourceOwnerInfo:
        """Internal relationship metadata; this does not grant directory access or execution rights."""
        query = select(IdentityUser.id, IdentityUser.username, IdentityUser.is_active, IdentityUser.deleted_at).where(
            IdentityUser.id == user_id
        )
        if lock:
            query = query.with_for_update(read=True)
        user = (await session.execute(query)).one_or_none()
        state = 'deleted' if user is None or user.deleted_at is not None else 'active' if user.is_active else 'disabled'
        return ResourceOwnerInfo(id=user_id, username=user.username if user else '', state=state)

    async def principal_for_user(self, session: AsyncSession, user_id: UUID) -> Principal:
        user = await session.scalar(
            select(IdentityUser).where(IdentityUser.id == user_id).execution_options(populate_existing=True)
        )
        if user is None or not user.is_active or user.deleted_at is not None:
            raise AppError('work_owner_unavailable', '任务所有者不可用', 404)
        return await self._principal(session, user)

    async def is_active(self, session: AsyncSession, user_id: UUID) -> bool:
        user = await session.scalar(
            select(IdentityUser).where(IdentityUser.id == user_id).execution_options(populate_existing=True)
        )
        return user is not None and user.is_active and user.deleted_at is None

    async def _principal(self, session: AsyncSession, user: IdentityUser) -> Principal:
        permissions = await session.scalars(
            select(IdentityRole.permissions)
            .join(IdentityUserRole)
            .where(
                IdentityUserRole.user_id == user.id,
                IdentityRole.is_active.is_(True),
                IdentityRole.system_key.is_(None),
            )
        )
        # Filter each role before union: another role must never reactivate retained, disabled child settings.
        granted = frozenset(code for group in permissions for code in effective_permissions(group))
        department = None
        if user.department_id is not None:
            department = await session.scalar(
                select(IdentityDepartment.id).where(
                    IdentityDepartment.id == user.department_id, IdentityDepartment.is_active
                )
            )
        return Principal(user.id, user.username, user.is_admin, granted, department, display_name=user.display_name)

    async def department_of(self, session: AsyncSession, user_id: UUID) -> UUID | None:
        return await session.scalar(select(IdentityUser.department_id).where(IdentityUser.id == user_id))

    async def managed_member_scope(self, session: AsyncSession, principal: Principal) -> tuple[UUID, ...] | None:
        own, descendants, platform = MEMBER_SCOPE_CODES
        if principal.is_admin:
            return None
        if principal.has_any_permission(own, descendants):
            return await self.department_scope(
                session, principal, descendants=principal.has_any_permission(descendants)
            )
        return None if principal.has_any_permission(platform) else ()

    async def department_scope(
        self, session: AsyncSession, principal: Principal, *, descendants: bool
    ) -> tuple[UUID, ...]:
        root = principal.department_id
        if root is None:
            return ()
        if not descendants:
            return (root,)
        children: dict[UUID, list[UUID]] = {}
        for identifier, parent in await session.execute(
            select(IdentityDepartment.id, IdentityDepartment.parent_id).where(IdentityDepartment.is_active)
        ):
            if parent is not None:
                children.setdefault(parent, []).append(identifier)
        result = {root}
        pending = [root]
        while pending:
            for child in children.get(pending.pop(), []):
                if child not in result:
                    result.add(child)
                    pending.append(child)
        return tuple(sorted(result))

    async def active_departments(self, session: AsyncSession) -> list[tuple[UUID, str]]:
        rows = await session.execute(
            select(IdentityDepartment.id, IdentityDepartment.name)
            .where(IdentityDepartment.is_active)
            .order_by(IdentityDepartment.name, IdentityDepartment.id)
        )
        return list(rows.tuples())

    async def hash_password(self, password: str, *, username: str = '') -> str:
        validate_new_password(password, username=username)
        async with self._password_slots:
            return await asyncio.to_thread(self._hasher.hash, password)

    def __init__(
        self, session_ttl_seconds: int = 86400, *, enforce_sso: bool = False, force_local: bool = False
    ) -> None:
        self._enforce_sso = enforce_sso
        self._force_local = force_local
        self._hasher = PasswordHasher()
        self._password_slots = asyncio.Semaphore(PASSWORD_WORKERS)
        self._session_ttl = session_ttl_seconds
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(32))

    async def create_user(
        self, session: AsyncSession, *, username: str, password: str, is_admin: bool = False
    ) -> Principal:
        if not re.fullmatch(r'[a-zA-Z0-9_.@-]{3,80}', username):
            raise AppError('invalid_identity', '用户名无效')
        existing = await session.scalar(select(IdentityUser.id).where(IdentityUser.username == username))
        if existing is not None:
            raise AppError('username_exists', '用户名已存在', 409)
        password_hash = await self.hash_password(password, username=username)
        user = IdentityUser(username=username, password_hash=password_hash, is_admin=is_admin)
        session.add(user)
        await session.flush()
        await sync_builtin_role_membership(session, user.id, is_admin=user.is_admin)
        return Principal(user.id, user.username, user.is_admin)

    async def login(self, session: AsyncSession, *, username: str, password: str) -> tuple[Principal, str]:
        user = await session.scalar(
            select(IdentityUser).where(IdentityUser.username == username).execution_options(populate_existing=True)
        )
        encoded = user.password_hash if user is not None else self._dummy_hash
        try:
            async with self._password_slots:
                await asyncio.to_thread(self._hasher.verify, encoded, password)
        except (VerificationError, InvalidHashError) as exc:
            raise AppError('invalid_credentials', '用户名或密码错误', 401) from exc
        if user is None:
            raise AppError('invalid_credentials', '用户名或密码错误', 401)
        if self._enforce_sso:
            policy = await policy_row(session)
            employee = await session.scalar(select(SsoEmployee).where(SsoEmployee.user_id == user.id))
            if employee and not employee.active:
                raise AppError('invalid_credentials', '用户名或密码错误', 401)
            if self._force_local and not user.is_admin:
                raise AppError('sso_recovery', '应急期间仅允许超级管理员本地登录', 403)
            if not self._force_local and (
                policy.mode == 'sso' or (policy.mode == 'mixed' and employee and not employee.allow_password)
            ):
                raise AppError('sso_required', '请使用综管平台登录', 403)
        # Argon2 runs without a database lock. Recheck under the same user lock used
        # by password resets and deactivation, retaining it until the caller commits.
        user = await session.scalar(
            select(IdentityUser)
            .where(IdentityUser.id == user.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if user is None or not user.is_active or user.deleted_at is not None or user.password_hash != encoded:
            raise AppError('invalid_credentials', '用户名或密码错误', 401)
        return await self._issue_session(session, user, via_sso=False)

    async def sso_login(self, session: AsyncSession, uid: str) -> tuple[Principal, str]:
        policy = await policy_row(session)
        if policy.mode == 'local' or self._force_local:
            raise AppError('sso_disabled', '综管登录尚未启用', 409)
        employee = await session.get(SsoEmployee, uid)
        if not employee or not employee.active or not employee.user_id:
            raise AppError('sso_unbound', '工号尚未绑定或已停用，请联系平台管理员', 403)
        user = await session.get(IdentityUser, employee.user_id, with_for_update=True, populate_existing=True)
        if not user or not user.is_active or user.deleted_at:
            raise AppError('sso_inactive', 'DAIP 账号已停用，请联系平台管理员', 403)
        return await self._issue_session(session, user, via_sso=True)

    async def via_sso(self, session: AsyncSession, token: str | None) -> bool:
        return bool(
            token
            and await session.scalar(
                select(IdentitySession.via_sso).where(
                    IdentitySession.token_hash == self._hash_token(token),
                    IdentitySession.expires_at > datetime.now(timezone.utc),
                )
            )
        )

    async def _issue_session(
        self, session: AsyncSession, user: IdentityUser, *, via_sso: bool
    ) -> tuple[Principal, str]:
        token = secrets.token_urlsafe(32)
        session.add(
            IdentitySession(
                token_hash=self._hash_token(token),
                via_sso=via_sso,
                user_id=user.id,
                expires_at=datetime.now(timezone.utc) + timedelta(seconds=self._session_ttl),
            )
        )
        await session.flush()
        return await self._principal(session, user), token

    async def authenticate(self, session: AsyncSession, token: str | None, *, lock: bool = False) -> Principal:
        if not token:
            raise AppError('unauthenticated', '请先登录', 401)
        query = (
            select(IdentityUser)
            .join(IdentitySession, IdentitySession.user_id == IdentityUser.id)
            .where(
                IdentitySession.token_hash == self._hash_token(token),
                IdentitySession.expires_at > datetime.now(timezone.utc),
                IdentityUser.is_active.is_(True),
                IdentityUser.deleted_at.is_(None),
            )
        )
        if lock:
            query = query.with_for_update(read=True)
        user = await session.scalar(query.execution_options(populate_existing=True))
        if user is None:
            raise AppError('unauthenticated', '登录状态已失效，请重新登录', 401)
        return await self._principal(session, user)

    async def logout(self, session: AsyncSession, token: str | None) -> None:
        if token:
            await session.execute(delete(IdentitySession).where(IdentitySession.token_hash == self._hash_token(token)))

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()
