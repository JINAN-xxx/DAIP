import re
from typing import TypeVar
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Select, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from zhiheng.modules.operations.contracts import (
    CreateNotice,
    LogInfo,
    LogKind,
    LogOutcome,
    NoticeInfo,
    NoticeKind,
    NoticeStatus,
    Page,
    Patch,
    PatchNotice,
)
from zhiheng.modules.operations.log_labels import matching_log_codes
from zhiheng.modules.operations.orm import Notice, OperationLog, Versioned
from zhiheng.shared.errors import AppError
from zhiheng.shared.principal import Principal
from zhiheng.shared.time import utcnow

Entity = TypeVar('Entity', bound=Versioned)
Info = TypeVar('Info', bound=BaseModel)
_SENSITIVE = re.compile(
    r'password|passwd|secret|token|cookie|authorization|api[ _-]?key|密钥|密码|令牌|://|[\{\[]', re.I
)
_CODE = re.compile(r'^[a-zA-Z][a-zA-Z0-9_.:-]{0,79}$')
MAX_SEARCH_BYTES = 2000
MAX_PAGE_SIZE = 100


class OperationsService:
    """Transactions belong to callers; every successful administration write adds its audit row."""

    @staticmethod
    def _pattern(search: str) -> str:
        try:
            encoded = search.encode('utf-8')
        except UnicodeError:
            raise AppError('invalid_operations_search', '搜索条件无效', 422) from None
        if '\x00' in search or len(encoded) > MAX_SEARCH_BYTES:
            raise AppError('invalid_operations_search', '搜索条件无效', 422)
        return '%' + search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'

    @staticmethod
    async def _page(
        session: AsyncSession,
        query: Select[tuple[Entity]],
        info: type[Info],
        *,
        page: int,
        page_size: int,
    ) -> Page[Info]:
        if page < 1 or not 1 <= page_size <= MAX_PAGE_SIZE:
            raise AppError('invalid_operations_page', '分页参数无效', 422)
        total = await session.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
        rows = await session.scalars(query.offset((page - 1) * page_size).limit(page_size))
        return Page(items=[info.model_validate(row) for row in rows], total=total or 0, page=page, page_size=page_size)

    @staticmethod
    async def _row(
        session: AsyncSession,
        model: type[Entity],
        identifier: UUID,
        *conditions: ColumnElement[bool],
        lock: bool = False,
    ) -> Entity:
        query = select(model).where(model.id == identifier, *conditions).execution_options(populate_existing=True)
        if lock:
            query = query.with_for_update()
        row = await session.scalar(query)
        if row is None:
            raise AppError('operations_not_found', '记录不存在', 404)
        return row

    async def _insert(
        self,
        session: AsyncSession,
        principal: Principal,
        model: type[Entity],
        fields: dict[str, object],
        resource: str,
    ) -> Entity:
        principal.require_permission('system:notices:create')
        if fields.get('status') == 'published':
            principal.require_permission('system:notices:publish')
        row = model()
        for key, value in fields.items():
            setattr(row, key, value)
        try:
            async with session.begin_nested():
                session.add(row)
                await session.flush()
        except IntegrityError:
            raise AppError('operations_duplicate', '编码或值已存在', 409) from None
        await self.record(
            session, principal=principal, action=f'{resource}.create', resource_type=resource, resource_id=str(row.id)
        )
        return row

    async def _update(
        self,
        session: AsyncSession,
        principal: Principal,
        model: type[Notice],
        identifier: UUID,
        body: Patch,
        resource: str,
        *conditions: ColumnElement[bool],
    ) -> Notice:
        changes = body.model_dump(exclude_unset=True, exclude={'expected_version'})
        previous = await self._row(session, model, identifier, *conditions, lock=True)
        if 'status' in changes and changes['status'] != previous.status:
            principal.require_permission('system:notices:publish')
        if any(value != getattr(previous, key) for key, value in changes.items() if key != 'status'):
            principal.require_permission('system:notices:update')
        try:
            async with session.begin_nested():
                changed = await session.scalar(
                    update(model)
                    .where(model.id == identifier, model.version == body.expected_version, *conditions)
                    .values(**changes, version=body.expected_version + 1, updated_at=utcnow())
                    .returning(model.id)
                )
        except IntegrityError:
            raise AppError('operations_duplicate', '编码或值已存在', 409) from None
        row = await self._row(session, model, identifier, *conditions)
        if changed is None:
            raise AppError('operations_version_conflict', '记录已更新，请刷新后重试', 409)
        await self.record(
            session,
            principal=principal,
            action=f'{resource}.update',
            resource_type=resource,
            resource_id=str(identifier),
        )
        return row

    async def _delete(
        self,
        session: AsyncSession,
        principal: Principal,
        model: type[Entity],
        identifier: UUID,
        expected_version: int,
        resource: str,
        *conditions: ColumnElement[bool],
    ) -> None:
        principal.require_permission('system:notices:delete')
        if isinstance(expected_version, bool) or expected_version < 1:
            raise AppError('invalid_operations_version', '版本参数无效', 422)
        try:
            async with session.begin_nested():
                changed = await session.scalar(
                    delete(model)
                    .where(model.id == identifier, model.version == expected_version, *conditions)
                    .returning(model.id)
                )
        except IntegrityError:
            raise AppError('operations_in_use', '记录仍有依赖数据，不能删除', 409) from None
        if changed is None:
            await self._row(session, model, identifier, *conditions)
            raise AppError('operations_version_conflict', '记录已更新，请刷新后重试', 409)
        await self.record(
            session,
            principal=principal,
            action=f'{resource}.delete',
            resource_type=resource,
            resource_id=str(identifier),
        )

    async def list_notices(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        search: str = '',
        status: NoticeStatus | None = None,
        kind: NoticeKind | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Page[NoticeInfo]:
        principal.require_permission('system:notices:read')
        pattern = self._pattern(search)
        query = select(Notice).where(Notice.title.ilike(pattern, escape='\\'))
        if status is not None:
            query = query.where(Notice.status == status)
        if kind is not None:
            query = query.where(Notice.kind == kind)
        return await self._page(
            session, query.order_by(Notice.created_at.desc(), Notice.id), NoticeInfo, page=page, page_size=page_size
        )

    async def get_notice(self, session: AsyncSession, principal: Principal, notice_id: UUID) -> NoticeInfo:
        principal.require_permission('system:notices:read')
        return NoticeInfo.model_validate(await self._row(session, Notice, notice_id))

    async def create_notice(self, session: AsyncSession, principal: Principal, body: CreateNotice) -> NoticeInfo:
        principal.require_permission('system:notices:create')
        return NoticeInfo.model_validate(await self._insert(session, principal, Notice, body.model_dump(), 'notice'))

    async def update_notice(
        self, session: AsyncSession, principal: Principal, notice_id: UUID, body: PatchNotice
    ) -> NoticeInfo:
        principal.require_any_permission('system:notices:update', 'system:notices:publish')
        return NoticeInfo.model_validate(await self._update(session, principal, Notice, notice_id, body, 'notice'))

    async def delete_notice(
        self, session: AsyncSession, principal: Principal, notice_id: UUID, *, expected_version: int
    ) -> None:
        principal.require_permission('system:notices:delete')
        await self._delete(session, principal, Notice, notice_id, expected_version, 'notice')

    async def published_notices(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> Page[NoticeInfo]:
        # Authentication is supplied by the route. All authenticated users can read published text.
        query = select(Notice).where(Notice.status == 'published')
        return await self._page(
            session, query.order_by(Notice.created_at.desc(), Notice.id), NoticeInfo, page=page, page_size=page_size
        )

    async def record(
        self,
        session: AsyncSession,
        *,
        principal: Principal | None,
        action: str,
        resource_type: str = '',
        resource_id: str | None = None,
        outcome: LogOutcome = 'success',
        message: str = '',
        kind: LogKind = 'operation',
        username: str = '',
    ) -> None:
        """Record only a structured summary: never pass request bodies, URLs, credentials or exceptions."""
        if kind not in ('login', 'operation') or outcome not in ('success', 'failed'):
            raise ValueError('日志类型或结果无效')
        action = action if _CODE.fullmatch(action) else kind
        resource_type = resource_type if _CODE.fullmatch(resource_type) else ''
        if resource_id is not None:
            try:
                resource_id = str(UUID(resource_id))
            except (ValueError, AttributeError):
                resource_id = None
        username = principal.username if principal is not None else username
        if re.fullmatch(r'[a-zA-Z0-9_.@-]{3,80}', username) is None:
            username = '[无效账号]'
        if _SENSITIVE.search(message):
            message = '已省略敏感内容'
        message = ''.join(character for character in message if character.isprintable())[:500]
        session.add(
            OperationLog(
                kind=kind,
                action=action,
                username=username,
                resource_type=resource_type,
                resource_id=resource_id,
                outcome=outcome,
                message=message,
            )
        )
        await session.flush()

    async def list_logs(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        kind: LogKind | None = None,
        outcome: LogOutcome | None = None,
        search: str = '',
        page: int = 1,
        page_size: int = 20,
    ) -> Page[LogInfo]:
        principal.require_permission('system:logs:read')
        pattern = self._pattern(search)
        actions, resources = matching_log_codes(search)
        query = select(OperationLog).where(
            or_(
                OperationLog.username.ilike(pattern, escape='\\'),
                OperationLog.action.ilike(pattern, escape='\\'),
                OperationLog.resource_type.ilike(pattern, escape='\\'),
                OperationLog.message.ilike(pattern, escape='\\'),
                OperationLog.resource_id.ilike(pattern, escape='\\'),
                OperationLog.action.in_(actions),
                OperationLog.resource_type.in_(resources),
            )
        )
        if kind is not None:
            query = query.where(OperationLog.kind == kind)
        if outcome is not None:
            query = query.where(OperationLog.outcome == outcome)
        if page < 1 or not 1 <= page_size <= MAX_PAGE_SIZE:
            raise AppError('invalid_operations_page', '分页参数无效', 422)
        total = await session.scalar(select(func.count()).select_from(query.subquery()))
        rows = await session.scalars(
            query.order_by(OperationLog.created_at.desc(), OperationLog.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return Page(
            items=[LogInfo.model_validate(row) for row in rows], total=total or 0, page=page, page_size=page_size
        )
