"""Transactional administration of identity and authorization resources."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, cast

from pydantic import SecretStr, ValidationError
from sqlalchemy import delete, func, or_, select, update

from daip.modules.identity.admin_contracts import CREATE_SCHEMAS, PATCH_SCHEMAS, PasswordReset
from daip.modules.identity.admin_orm import (
    IdentityDepartment,
    IdentityRole,
    IdentityUserRole,
)
from daip.modules.identity.admin_permissions import (
    PERMISSION_CODES,
    permission_catalog,
    without_retired_permissions,
)
from daip.modules.identity.builtin_roles import sync_builtin_role_membership
from daip.modules.identity.orm import IdentitySession, IdentityUser
from daip.modules.identity.sso_orm import SsoEmployee
from daip.shared.errors import AppError
from daip.shared.permission_policy import (
    DEPARTMENT_USAGE_SCOPE_CODES,
    MEMBER_SCOPE_CODES,
    invalid_dependencies,
    is_granted,
)

if TYPE_CHECKING:
    import builtins
    from collections.abc import Mapping
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from daip.modules.identity.service import IdentityService
    from daip.shared.principal import Principal

AdminRow = IdentityUser | IdentityRole | IdentityDepartment
MODELS: dict[str, type[AdminRow]] = {
    'users': IdentityUser,
    'roles': IdentityRole,
    'departments': IdentityDepartment,
}
MAX_PAGE_SIZE = 200
DTO_FIELDS = {
    'users': ('username', 'display_name', 'email', 'phone', 'department_id', 'is_active', 'is_admin', 'remark'),
    'roles': ('code', 'name', 'permissions', 'is_active', 'remark', 'system_key'),
    'departments': ('parent_id', 'name', 'sort_order', 'leader', 'phone', 'email', 'is_active'),
}


def _error(code: str, message: str, status: int = 400) -> AppError:
    return AppError(code, message, status)


def _page(items: builtins.list[dict[str, Any]], total: int, page: int, page_size: int) -> dict[str, Any]:
    return {'items': items, 'total': total, 'page': page, 'page_size': page_size}


class IdentityAdminService:
    def __init__(self, identity: IdentityService) -> None:
        self.identity = identity

    async def _require_scoped_member(
        self, session: AsyncSession, principal: Principal, user: IdentityUser
    ) -> tuple[UUID, ...] | None:
        scope = await self.identity.managed_member_scope(session, principal)
        if scope is not None and (user.department_id not in scope or user.is_admin):
            raise _error('admin_resource_not_found', '管理资源不存在', 404)
        return scope

    @staticmethod
    def _model(kind: str) -> type[AdminRow]:
        if kind not in MODELS:
            raise _error('admin_resource_not_found', '管理资源不存在', 404)
        return MODELS[kind]

    @staticmethod
    def _pagination(page: int, page_size: int) -> None:
        if page < 1 or not 1 <= page_size <= MAX_PAGE_SIZE:
            raise _error('invalid_pagination', '分页参数无效')

    @staticmethod
    def _validated(kind: str, fields: Mapping[str, Any], *, expected_version: int | None = None) -> dict[str, Any]:
        schemas = CREATE_SCHEMAS if expected_version is None else PATCH_SCHEMAS
        try:
            body = schemas[kind].model_validate(
                dict(fields) if expected_version is None else {**fields, 'expected_version': expected_version}
            )
        except (ValidationError, KeyError) as exc:
            raise _error('invalid_admin_fields', '管理字段无效，请检查必填项与字段格式', 422) from exc
        result = body.model_dump(exclude_unset=expected_version is not None)
        result.pop('expected_version', None)
        return result

    async def _row(self, session: AsyncSession, kind: str, identifier: UUID, *, lock: bool = False) -> AdminRow:
        model = self._model(kind)
        query = select(model).where(model.id == identifier)
        if kind == 'users':
            query = query.where(IdentityUser.deleted_at.is_(None))
        if lock:
            query = query.with_for_update()
        row = await session.scalar(query.execution_options(populate_existing=True))
        if row is None:
            raise _error('admin_resource_not_found', '管理记录不存在', 404)
        return cast('AdminRow', row)

    @staticmethod
    async def _guard_directory_change(session: AsyncSession, row: AdminRow, values: dict[str, Any]) -> None:
        if isinstance(row, IdentityDepartment) and row.idm_id:
            raise _error('idm_managed', '综管部门由组织同步维护', 409)
        if not isinstance(row, IdentityUser):
            return
        employee = await session.scalar(select(SsoEmployee).where(SsoEmployee.user_id == row.id))
        if not employee:
            return
        if values.get('is_active') is True and not employee.active:
            raise _error('idm_inactive', '该工号已在综管停用，暂时无法启用', 409)
        if any(k in values and values[k] != getattr(row, k) for k in ('department_id', 'display_name')):
            raise _error('idm_managed', '已绑定人员的姓名和部门由综管同步维护', 409)

    async def _dto(self, session: AsyncSession, kind: str, row: AdminRow) -> dict[str, Any]:
        result = {
            field: getattr(row, field) for field in ('id', 'version', 'created_at', 'updated_at', *DTO_FIELDS[kind])
        }
        if isinstance(row, IdentityDepartment) and row.idm_id:
            result['directory_managed'] = True
        if kind == 'users':
            assignments = (
                await session.execute(
                    select(IdentityUserRole.role_id, IdentityRole.name, IdentityDepartment.name, SsoEmployee.user_id)
                    .select_from(IdentityUser)
                    .outerjoin(IdentityDepartment, IdentityDepartment.id == IdentityUser.department_id)
                    .outerjoin(SsoEmployee, SsoEmployee.user_id == IdentityUser.id)
                    .outerjoin(IdentityUserRole, IdentityUserRole.user_id == IdentityUser.id)
                    .outerjoin(IdentityRole, IdentityRole.id == IdentityUserRole.role_id)
                    .where(IdentityUser.id == row.id)
                    .order_by(IdentityUserRole.role_id)
                )
            ).all()
            if assignments and assignments[0][3]:
                result['directory_managed'] = True
            result['department_name'] = assignments[0][2] if assignments else None
            result['role_ids'] = [role_id for role_id, _, _, _ in assignments if role_id is not None]
            result['role_names'] = [name for _, name, _, _ in assignments if name is not None]
        if kind == 'roles':
            assert isinstance(row, IdentityRole)
            result['permissions'] = without_retired_permissions(row.permissions)
            result['member_count'] = int(
                await session.scalar(
                    select(func.count()).select_from(IdentityUserRole).where(IdentityUserRole.role_id == row.id)
                )
                or 0
            )
        return result

    async def list(
        self,
        session: AsyncSession,
        principal: Principal,
        kind: str,
        *,
        search: str = '',
        page: int = 1,
        page_size: int = 20,
        is_active: bool | None = None,
    ) -> dict[str, Any]:
        model = self._model(kind)
        principal.require_permission(f'system:{kind}:read')
        self._pagination(page, page_size)
        query = select(model)
        if kind == 'users':
            query = query.where(IdentityUser.deleted_at.is_(None))
            scope = await self.identity.managed_member_scope(session, principal)
            if scope is not None:
                query = query.where(IdentityUser.department_id.in_(scope), IdentityUser.is_admin.is_(False))
        if is_active is not None:
            query = query.where(model.__table__.c.is_active.is_(is_active))
        if search:
            escaped = search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            names = (
                ('username', 'display_name', 'email', 'phone')
                if kind == 'users'
                else (('name', 'code') if kind == 'roles' else ('name',))
            )
            query = query.where(or_(*(getattr(model, name).ilike(f'%{escaped}%', escape='\\') for name in names)))
        total = int(await session.scalar(select(func.count()).select_from(query.subquery())) or 0)
        order = (model.__table__.c.sort_order, model.id) if kind == 'departments' else (model.id,)
        rows = await session.scalars(query.order_by(*order).offset((page - 1) * page_size).limit(page_size))
        return _page([await self._dto(session, kind, cast('AdminRow', row)) for row in rows], total, page, page_size)

    async def get(self, session: AsyncSession, principal: Principal, kind: str, identifier: UUID) -> dict[str, Any]:
        self._model(kind)
        principal.require_permission(f'system:{kind}:read')
        row = await self._row(session, kind, identifier)
        if isinstance(row, IdentityUser):
            await self._require_scoped_member(session, principal, row)
        return await self._dto(session, kind, row)

    @staticmethod
    def _grant_permissions(principal: Principal, permissions: builtins.list[str]) -> builtins.list[str]:
        proposed = frozenset(permissions)
        if not proposed <= PERMISSION_CODES:
            raise _error('unknown_permission', '包含未接通的权限代码')
        if invalid_dependencies(proposed):
            raise _error('permission_dependency', '请先授予同一模块的查看权限')
        if 'system:users:read' in proposed and len(proposed.intersection(MEMBER_SCOPE_CODES)) != 1:
            raise _error('invalid_member_scope', '请选择一项用户管理范围')
        if len(proposed.intersection(DEPARTMENT_USAGE_SCOPE_CODES)) > 1:
            raise _error('invalid_department_usage_scope', '请选择一项部门用量查看范围')
        if not principal.is_admin and not proposed <= principal.permissions:
            raise _error('permission_escalation', '不能授予超出本人范围的权限', 403)
        return sorted(proposed)

    async def _lock_tree(self, session: AsyncSession, kind: str) -> None:
        model = self._model(kind)
        # A shared ordered lock serializes reparenting, including changes on different nodes.
        await session.execute(select(model.id).order_by(model.id).with_for_update())

    async def _parent(self, session: AsyncSession, kind: str, parent_id: UUID | None, identifier: UUID | None) -> None:
        if parent_id is None:
            return
        visited = {identifier} if identifier is not None else set()
        current: UUID | None = parent_id
        while current is not None:
            if current in visited:
                raise _error('tree_cycle', '上级设置会形成循环')
            visited.add(current)
            parent = await self._row(session, kind, current)
            assert isinstance(parent, IdentityDepartment)
            current = parent.parent_id

    async def _unique(
        self, session: AsyncSession, kind: str, fields: dict[str, Any], identifier: UUID | None = None
    ) -> None:
        key = {'users': 'username', 'roles': 'code'}.get(kind)
        if key and key in fields:
            model = self._model(kind)
            query = select(model.id).where(getattr(model, key) == fields[key])
            if identifier is not None:
                query = query.where(model.id != identifier)
            if await session.scalar(query) is not None:
                raise _error('admin_unique_conflict', '名称代码或路径已存在', 409)

    async def _user_references(
        self,
        session: AsyncSession,
        principal: Principal,
        fields: dict[str, Any],
        *,
        existing_user: IdentityUser | None = None,
    ) -> None:
        if fields.get('department_id') is not None:
            department = await self._row(session, 'departments', fields['department_id'], lock=True)
            assert isinstance(department, IdentityDepartment)
            if not department.is_active and (existing_user is None or existing_user.department_id != department.id):
                raise _error('inactive_department', '不能选择已停用部门')
        for kind, field, membership, reference_key in (
            ('roles', 'role_ids', IdentityUserRole, IdentityUserRole.role_id),
        ):
            if field not in fields:
                continue
            existing_ids = (
                set(await session.scalars(select(reference_key).where(membership.user_id == existing_user.id)))
                if existing_user is not None
                else set()
            )
            fields[field] = sorted(set(fields[field]), key=str)
            for identifier in tuple(fields[field]):
                reference = await self._row(session, kind, identifier, lock=True)
                assert isinstance(reference, IdentityRole)
                if not reference.is_active and identifier not in existing_ids:
                    raise _error('inactive_assignment', '不能分配已停用角色')
                if isinstance(reference, IdentityRole):
                    if reference.system_key is not None:
                        final_admin = fields.get('is_admin', existing_user.is_admin if existing_user else False)
                        if not principal.is_admin or not (final_admin or (existing_user and existing_user.is_admin)):
                            raise _error('builtin_role_assignment_forbidden', '内置角色由超级管理员身份自动维护', 403)
                        fields[field].remove(identifier)
                        continue
                    self._grant_permissions(principal, without_retired_permissions(reference.permissions))

    async def _memberships(self, session: AsyncSession, user_id: UUID, fields: dict[str, Any]) -> None:
        for field, model, key in (('role_ids', IdentityUserRole, 'role_id'),):
            if field in fields:
                await session.execute(delete(model).where(model.user_id == user_id))
                session.add_all([model(user_id=user_id, **{key: identifier}) for identifier in fields.pop(field)])
        await session.flush()

    @staticmethod
    def _protect_builtin_role(row: IdentityRole) -> None:
        if row.system_key is not None:
            raise _error('builtin_role_protected', '系统内置角色由系统维护，不能修改或删除', 409)

    @staticmethod
    def _manage_user(principal: Principal, row: IdentityUser | None, fields: dict[str, Any]) -> None:
        if not principal.is_admin and ((row is not None and row.is_admin) or fields.get('is_admin', False)):
            raise _error('super_admin_protected', '仅超级管理员可管理超级管理员账号', 403)
        if (
            row is not None
            and row.id == principal.id
            and (fields.get('is_active') is False or (row.is_admin and fields.get('is_admin') is False))
        ):
            raise _error('self_account_protected', '不能停用本人或撤销本人的超级管理员身份', 409)

    async def _admin_guard(self, session: AsyncSession) -> builtins.list[UUID]:
        return list(
            await session.scalars(
                select(IdentityUser.id)
                .where(
                    IdentityUser.is_admin.is_(True),
                    IdentityUser.is_active.is_(True),
                    IdentityUser.deleted_at.is_(None),
                )
                .order_by(IdentityUser.id)
                .with_for_update()
            )
        )

    async def _manage_user_roles(
        self, session: AsyncSession, principal: Principal, user_id: UUID, *, department_scoped: bool = False
    ) -> None:
        if principal.is_admin:
            return
        roles = await session.scalars(
            select(IdentityRole).join(IdentityUserRole).where(IdentityUserRole.user_id == user_id)
        )
        for role in roles:
            permissions = without_retired_permissions(role.permissions)
            if (
                department_scoped
                and role.is_active
                and any(is_granted(permissions, permission) for permission in MEMBER_SCOPE_CODES)
            ):
                raise _error('department_manager_protected', '部门管理员账号由平台管理员管理', 403)
            self._grant_permissions(principal, permissions)

    async def _cas(
        self,
        session: AsyncSession,
        kind: str,
        row: AdminRow,
        fields: dict[str, Any],
        expected_version: int,
    ) -> None:
        model = self._model(kind)
        if row.version != expected_version:
            raise _error('version_conflict', '记录已被其他操作修改，请刷新后重试', 409)
        changed = await session.scalar(
            update(model)
            .where(model.id == row.id, model.version == expected_version)
            .values(**fields, version=expected_version + 1, updated_at=datetime.now(timezone.utc))
            .returning(model.id)
            .execution_options(synchronize_session=False)
        )
        if changed is None:
            raise _error('version_conflict', '记录已被其他操作修改，请刷新后重试', 409)
        await session.refresh(row)

    async def effective_permissions(self, session: AsyncSession, principal: Principal, user_id: UUID) -> dict[str, Any]:
        principal.require_permission('system:users:read')
        user = await self._row(session, 'users', user_id)
        assert isinstance(user, IdentityUser)
        await self._require_scoped_member(session, principal, user)
        roles = list(
            await session.scalars(
                select(IdentityRole)
                .join(IdentityUserRole)
                .where(
                    IdentityUserRole.user_id == user_id,
                    IdentityRole.is_active.is_(True),
                    IdentityRole.system_key.is_(None),
                )
                .order_by(IdentityRole.name, IdentityRole.id)
            )
        )
        items = []
        if user.is_active:
            for item in permission_catalog():
                sources = (
                    ['超级管理员']
                    if user.is_admin
                    else [role.name for role in roles if is_granted(role.permissions, item['code'])]
                )
                if sources:
                    items.append({**item, 'roles': sources})
        return {'user_id': str(user_id), 'is_active': user.is_active, 'items': items}

    async def _authorize_changes(
        self, session: AsyncSession, principal: Principal, kind: str, row: AdminRow, values: dict[str, Any]
    ) -> None:
        prefix = f'system:{kind}:'
        if 'is_active' in values and values['is_active'] != row.is_active:
            principal.require_permission(prefix + 'toggle')
        if kind == 'users' and 'role_ids' in values:
            assigned = set(
                await session.scalars(select(IdentityUserRole.role_id).where(IdentityUserRole.user_id == row.id))
            )
            if assigned != set(values['role_ids']):
                principal.require_permission(prefix + 'assign_roles')
        if (
            isinstance(row, IdentityRole)
            and 'permissions' in values
            and set(values['permissions']) != set(row.permissions)
        ):
            principal.require_permission(prefix + 'grant')
        excluded = {'is_active', 'role_ids', 'permissions'}
        if any(getattr(row, key, None) != value for key, value in values.items() if key not in excluded):
            principal.require_permission(prefix + 'update')

    async def create(
        self,
        session: AsyncSession,
        principal: Principal,
        kind: str,
        fields: Mapping[str, Any],
    ) -> dict[str, Any]:
        model = self._model(kind)
        principal.require_permission(f'system:{kind}:create')
        values = self._validated(kind, fields)
        await self._unique(session, kind, values)
        if kind == 'departments':
            await self._lock_tree(session, kind)
            await self._parent(session, kind, values.get('parent_id'), None)
        if kind == 'roles':
            if values['permissions']:
                principal.require_permission('system:roles:grant')
            values['permissions'] = self._grant_permissions(principal, values['permissions'])
        if kind == 'users':
            scope = await self.identity.managed_member_scope(session, principal)
            if scope is not None:
                values['department_id'] = values.get('department_id') or principal.department_id
                if values['department_id'] not in scope or values.get('role_ids') or values.get('is_admin'):
                    raise _error('department_member_forbidden', '只能在授权部门新增普通成员', 403)
            if values.get('role_ids'):
                principal.require_permission('system:users:assign_roles')
            self._manage_user(principal, None, values)
            await self._user_references(session, principal, values)
            password: SecretStr = values.pop('password')
            user = await self.identity.create_user(
                session,
                username=values.pop('username'),
                password=password.get_secret_value(),
                is_admin=values.pop('is_admin'),
            )
            row = await self._row(session, 'users', user.id)
            await self._memberships(session, row.id, values)
            for key, value in values.items():
                setattr(row, key, value)
            assert isinstance(row, IdentityUser)
            await sync_builtin_role_membership(session, row.id, is_admin=row.is_admin)
        else:
            row = model(**values)
            session.add(row)
        await session.flush()
        return await self._dto(session, kind, row)

    async def update(
        self,
        session: AsyncSession,
        principal: Principal,
        kind: str,
        identifier: UUID,
        fields: Mapping[str, Any],
        *,
        expected_version: int,
    ) -> dict[str, Any]:
        self._model(kind)
        actions = {
            'users': ('update', 'toggle', 'assign_roles'),
            'roles': ('update', 'toggle', 'grant'),
            'departments': ('update', 'toggle'),
        }[kind]
        principal.require_any_permission(*(f'system:{kind}:{action}' for action in actions))
        values = self._validated(kind, fields, expected_version=expected_version)
        admins = await self._admin_guard(session) if kind == 'users' else []
        if kind == 'departments':
            await self._lock_tree(session, kind)
        row = await self._row(session, kind, identifier, lock=True)
        if row.version != expected_version:
            raise _error('version_conflict', '记录已被其他操作修改，请刷新后重试', 409)
        await self._authorize_changes(session, principal, kind, row, values)
        revoke_sessions = False
        if isinstance(row, IdentityUser):
            scope = await self._require_scoped_member(session, principal, row)
            if scope is not None and any(
                field in values and (field == 'role_ids' or values[field] != getattr(row, field))
                for field in ('department_id', 'is_admin', 'role_ids')
            ):
                raise _error('department_member_forbidden', '角色与部门调动由平台管理员处理', 403)
            self._manage_user(principal, row, values)
            await self._manage_user_roles(session, principal, row.id, department_scoped=scope is not None)
            revoke_sessions = values.get('is_active') is False or (
                'is_admin' in values and values['is_admin'] != row.is_admin
            )
            if (
                row.is_admin
                and row.is_active
                and (values.get('is_active') is False or values.get('is_admin') is False)
                and len(admins) <= 1
            ):
                raise _error('last_admin_protected', '必须保留至少一个启用的超级管理员', 409)
            await self._user_references(session, principal, values, existing_user=row)
            await self._memberships(session, row.id, values)
        if isinstance(row, IdentityRole):
            self._protect_builtin_role(row)
            self._grant_permissions(principal, without_retired_permissions(row.permissions))
            if 'permissions' in values:
                historical = set(row.permissions) - set(without_retired_permissions(row.permissions))
                requested = [code for code in values['permissions'] if code not in historical]
                values['permissions'] = self._grant_permissions(principal, requested)
        await self._guard_directory_change(session, row, values)
        if kind == 'departments' and 'parent_id' in values:
            await self._parent(session, kind, values['parent_id'], identifier)
        await self._unique(session, kind, values, identifier)
        await self._cas(session, kind, row, values, expected_version)
        if isinstance(row, IdentityUser):
            await sync_builtin_role_membership(session, row.id, is_admin=row.is_admin)
        if revoke_sessions:
            await session.execute(delete(IdentitySession).where(IdentitySession.user_id == row.id))
        return await self._dto(session, kind, row)

    async def delete(
        self,
        session: AsyncSession,
        principal: Principal,
        kind: str,
        identifier: UUID,
        *,
        expected_version: int,
    ) -> None:
        model = self._model(kind)
        principal.require_permission(f'system:{kind}:delete')
        admins = await self._admin_guard(session) if kind == 'users' else []
        if kind == 'departments':
            await self._lock_tree(session, kind)
        row = await self._row(session, kind, identifier, lock=True)
        if row.version != expected_version:
            raise _error('version_conflict', '记录已被其他操作修改，请刷新后重试', 409)
        if isinstance(row, IdentityUser):
            if await self._require_scoped_member(session, principal, row) is not None:
                raise _error('department_member_forbidden', '部门成员管理支持停用账号', 403)
            self._manage_user(principal, row, {})
            await self._manage_user_roles(session, principal, row.id)
            if row.id == principal.id:
                raise _error('self_account_protected', '不能删除本人账号', 409)
            if row.is_admin and row.is_active and len(admins) <= 1:
                raise _error('last_admin_protected', '必须保留至少一个启用的超级管理员', 409)
            await self._cas(
                session, kind, row, {'is_active': False, 'deleted_at': datetime.now(timezone.utc)}, expected_version
            )
            await session.execute(delete(IdentitySession).where(IdentitySession.user_id == row.id))
            return
        if isinstance(row, IdentityRole):
            self._protect_builtin_role(row)
            self._grant_permissions(principal, without_retired_permissions(row.permissions))
        await self._guard_directory_change(session, row, {})
        checks = []
        if kind == 'departments':
            checks.extend(
                [
                    select(model.id).where(model.__table__.c.parent_id == identifier).limit(1),
                    select(IdentityUser.id).where(IdentityUser.department_id == identifier).limit(1),
                ]
            )
        if kind == 'roles':
            checks.append(select(IdentityUserRole.user_id).where(IdentityUserRole.role_id == identifier).limit(1))
        for query in checks:
            if await session.scalar(query) is not None:
                raise _error('resource_in_use', '记录存在下级或关联用户，不能删除', 409)
        removed = await session.scalar(
            delete(model).where(model.id == identifier, model.version == expected_version).returning(model.id)
        )
        if removed is None:
            raise _error('version_conflict', '记录已被其他操作修改，请刷新后重试', 409)

    async def reset_password(
        self,
        session: AsyncSession,
        principal: Principal,
        identifier: UUID,
        password: str,
        *,
        expected_version: int,
    ) -> dict[str, Any]:
        principal.require_permission('system:users:reset_password')
        try:
            PasswordReset(password=password, expected_version=expected_version)
        except ValidationError as exc:
            raise _error('invalid_password', '密码长度须为 12 到 1024 个字符', 422) from exc
        row = await self._row(session, 'users', identifier, lock=True)
        assert isinstance(row, IdentityUser)
        if await self._require_scoped_member(session, principal, row) is not None:
            raise _error('department_member_forbidden', '重置密码由平台管理员处理', 403)
        self._manage_user(principal, row, {})
        await self._manage_user_roles(session, principal, row.id)
        password_hash = await self.identity.hash_password(password, username=row.username)
        await self._cas(session, 'users', row, {'password_hash': password_hash}, expected_version)
        await session.execute(delete(IdentitySession).where(IdentitySession.user_id == identifier))
        return await self._dto(session, 'users', row)

    async def user_options(self, session: AsyncSession, principal: Principal) -> dict[str, Any]:
        principal.require_permission('system:users:read')
        scope = await self.identity.managed_member_scope(session, principal)
        query = select(IdentityDepartment).where(IdentityDepartment.is_active.is_(True))
        if scope is not None:
            query = query.where(IdentityDepartment.id.in_(scope))
        departments = (
            await session.scalars(
                query.order_by(IdentityDepartment.sort_order, IdentityDepartment.name, IdentityDepartment.id)
            )
        ).all()
        visible_ids = {row.id for row in departments}
        roles = []
        if scope is None:
            rows = await session.scalars(
                select(IdentityRole)
                .where(IdentityRole.is_active.is_(True))
                .order_by(IdentityRole.name, IdentityRole.id)
            )
            roles = [
                {'id': row.id, 'name': row.name, 'system_key': row.system_key}
                for row in rows
                if principal.is_admin
                or (
                    row.system_key is None
                    and frozenset(without_retired_permissions(row.permissions)) <= principal.permissions
                )
            ]
        return {
            'departments': [
                {'id': row.id, 'name': row.name, 'parent_id': row.parent_id if row.parent_id in visible_ids else None}
                for row in departments
            ],
            'roles': roles,
        }

    async def list_sessions(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        current_token: str | None = None,
        search: str = '',
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        principal.require_permission('system:sessions:read')
        self._pagination(page, page_size)
        query = (
            select(IdentitySession, IdentityUser.username)
            .join(IdentityUser)
            .where(
                IdentitySession.expires_at > datetime.now(timezone.utc),
                IdentityUser.is_active.is_(True),
                IdentityUser.deleted_at.is_(None),
            )
        )
        if search:
            escaped = search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            query = query.where(IdentityUser.username.ilike(f'%{escaped}%', escape='\\'))
        total = int(await session.scalar(select(func.count()).select_from(query.subquery())) or 0)
        rows = await session.execute(
            query.order_by(IdentitySession.created_at.desc().nullslast(), IdentitySession.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        current_hash = self.identity._hash_token(current_token) if current_token else None
        return _page(
            [
                {
                    'session_id': row.id,
                    'user_id': row.user_id,
                    'username': username,
                    'version': row.version,
                    'created_at': row.created_at,
                    'expires_at': row.expires_at,
                    'is_current': row.token_hash == current_hash,
                }
                for row, username in rows
            ],
            total,
            page,
            page_size,
        )

    async def revoke_session(
        self,
        session: AsyncSession,
        principal: Principal,
        identifier: UUID,
        *,
        current_token: str | None = None,
        expected_version: int,
    ) -> None:
        principal.require_permission('system:sessions:revoke')
        row = await session.scalar(select(IdentitySession).where(IdentitySession.id == identifier).with_for_update())
        if row is None:
            raise _error('session_not_found', '会话不存在', 404)
        if current_token and row.token_hash == self.identity._hash_token(current_token):
            raise _error('current_session_protected', '不能强制退出当前会话，请使用退出登录', 409)
        target = await session.get(IdentityUser, row.user_id)
        if target is not None and target.is_admin and not principal.is_admin:
            raise _error('super_admin_protected', '仅超级管理员可退出超级管理员会话', 403)
        removed = await session.scalar(
            delete(IdentitySession)
            .where(
                IdentitySession.id == identifier,
                IdentitySession.version == expected_version,
            )
            .returning(IdentitySession.id)
        )
        if removed is None:
            raise _error('version_conflict', '会话版本已变化，请刷新后重试', 409)
