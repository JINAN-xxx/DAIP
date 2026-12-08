import hashlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from typing import Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import DateTime, and_, delete, func, literal, or_, select, text, update
from sqlalchemy import cast as sql_cast
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Load
from sqlalchemy.sql.elements import ColumnElement

from zhiheng.modules.skills.contracts import (
    DraftInfo,
    ResourceSkillInfo,
    RevisionContent,
    RevisionInfo,
    SkillAccess,
    SkillApplicationInfo,
    SkillApplicationStatus,
    SkillCatalog,
    SkillConfirmation,
    SkillImportAction,
    SkillInfo,
    SkillPage,
    SkillRevisionValue,
    SkillSelection,
    SkillStatus,
)
from zhiheng.modules.skills.orm import Skill, SkillApplication, SkillDraft, SkillLegacyBinding, SkillRevision
from zhiheng.modules.skills.package import ParsedSkillPackage, SkillPackageParser
from zhiheng.modules.skills.validation import is_valid_slug, platform_skill_id, platform_skill_slug, validate_search
from zhiheng.shared.approval_updates import ApprovalUpdate
from zhiheng.shared.errors import AppError
from zhiheng.shared.platform_permissions import has_capability, require_capability
from zhiheng.shared.principal import Principal
from zhiheng.shared.time import utcnow

MAX_FILENAME_LENGTH = 255
MAX_SELECTION = 5
MAX_SELECTION_BYTES = 32 * 1024


def revision_columns(*, content: bool = False) -> Load:
    columns = (
        SkillRevision.id,
        SkillRevision.skill_id,
        SkillRevision.name,
        SkillRevision.description,
        SkillRevision.package_version,
        SkillRevision.content_hash,
        SkillRevision.package_sha,
        SkillRevision.filename,
        SkillRevision.file_count,
        SkillRevision.total_bytes,
    )
    return Load(SkillRevision).load_only(*columns, *([SkillRevision.content] if content else []), raiseload=True)


def _published_skill() -> ColumnElement[bool]:
    return and_(Skill.platform_revision_id == SkillRevision.id, Skill.deleted_at.is_(None))


class SkillService:
    async def initialize_admin_library(self, session: AsyncSession, owner_id: UUID) -> None:
        """Install the archived templates as unpublished personal skills."""
        templates = (
            await session.execute(
                select(Skill, SkillRevision)
                .join(SkillRevision, Skill.revision_id == SkillRevision.id)
                .where(Skill.owner_id.is_(None), Skill.legacy_archive.is_(True), Skill.source == 'builtin')
                .order_by(Skill.slug)
            )
        ).all()
        for template, revision in templates:
            await self._lock_slug(session, owner_id, template.slug)
            if await session.scalar(select(Skill.id).where(Skill.owner_id == owner_id, Skill.slug == template.slug)):
                continue
            personal = Skill(owner_id=owner_id, slug=template.slug, revision_id=uuid4())
            session.add(personal)
            await session.flush()
            session.add(
                SkillRevision(
                    id=personal.revision_id,
                    skill_id=personal.id,
                    **{
                        column: getattr(revision, column)
                        for column in (
                            'name',
                            'description',
                            'package_version',
                            'content',
                            'content_hash',
                            'package_sha',
                            'package_bytes',
                            'filename',
                            'file_count',
                            'total_bytes',
                        )
                    },
                )
            )
            session.add(
                SkillLegacyBinding(
                    owner_id=owner_id,
                    legacy_skill_id=template.id,
                    personal_skill_id=personal.id,
                )
            )
        await session.flush()

    async def reference_ids(self, session: AsyncSession, owner_id: UUID, skill_id: UUID) -> tuple[UUID, ...]:
        await self._row(session, owner_id, skill_id)
        legacy = await session.scalars(
            select(SkillLegacyBinding.legacy_skill_id).where(
                SkillLegacyBinding.owner_id == owner_id,
                SkillLegacyBinding.personal_skill_id == skill_id,
            )
        )
        return (skill_id, *legacy)

    async def prepare(
        self,
        session: AsyncSession,
        principal: Principal,
        payload: bytes,
        *,
        filename: str,
        parsed: ParsedSkillPackage | None = None,
        target_check: Callable[[AsyncSession, UUID | None], Awaitable[None]] | None = None,
    ) -> DraftInfo:
        if len(filename) > MAX_FILENAME_LENGTH or '\x00' in filename:
            raise AppError('invalid_skill_package', '技能包文件名无效', 422)
        if parsed is None:
            parsed = await SkillPackageParser().parse_async(payload, filename=filename)
        if platform_skill_id(parsed.slug) is not None:
            raise AppError('reserved_skill_slug', '该技能标识由平台保留', 422)
        await self._lock_slug(session, principal.id, parsed.slug)
        skill = await session.scalar(
            select(Skill).where(Skill.owner_id == principal.id, Skill.slug == parsed.slug).with_for_update(read=True)
        )
        self._require_upload_target(skill)
        require_capability(principal, 'skills', 'create' if skill is None else 'update')
        if target_check is not None:
            await target_check(session, skill.id if skill is not None else None)
        current = (
            await session.get(SkillRevision, skill.revision_id, options=(revision_columns(),))
            if skill is not None
            else None
        )
        action = self._import_action(skill, current, parsed)
        draft = SkillDraft(
            owner_id=principal.id,
            expires_at=utcnow() + timedelta(seconds=3600),
            filename=filename,
            package_bytes=payload,
            package_sha=hashlib.sha256(payload).hexdigest(),
            parsed_hash=parsed.parsed_hash,
            target_skill_id=skill.id if skill else None,
            target_version=skill.version if skill else None,
            action=action,
        )
        session.add(draft)
        await session.flush()
        return DraftInfo(
            draft_id=draft.id,
            expires_at=draft.expires_at,
            slug=parsed.slug,
            name=parsed.name,
            description=parsed.description,
            package_version=parsed.package_version,
            content_hash=parsed.content_hash,
            file_count=parsed.file_count,
            total_bytes=parsed.total_bytes,
            action=action,
            target_skill_id=draft.target_skill_id,
            expected_version=draft.target_version,
            current_package_version=current.package_version if current else None,
        )

    async def draft_package(self, session: AsyncSession, owner_id: UUID, draft_id: UUID) -> tuple[bytes, str] | None:
        draft = await session.scalar(
            select(SkillDraft).where(SkillDraft.id == draft_id, SkillDraft.owner_id == owner_id)
        )
        if draft is None:
            raise AppError('skill_draft_not_found', '技能导入草稿不存在', 404)
        if draft.confirmed_info is not None:
            return None
        if draft.expires_at <= utcnow():
            raise AppError('skill_draft_expired', '技能导入草稿已过期', 409)
        if hashlib.sha256(draft.package_bytes).hexdigest() != draft.package_sha:
            raise AppError('skill_draft_changed', '技能导入草稿校验失败', 409)
        return draft.package_bytes, draft.filename

    async def confirm(
        self,
        session: AsyncSession,
        principal: Principal,
        draft_id: UUID,
        *,
        parsed: ParsedSkillPackage | None = None,
        target_check: Callable[[AsyncSession, UUID | None], Awaitable[None]] | None = None,
    ) -> SkillInfo:
        return (
            await self.confirm_with_outcome(session, principal, draft_id, parsed=parsed, target_check=target_check)
        ).info

    async def confirm_with_outcome(
        self,
        session: AsyncSession,
        principal: Principal,
        draft_id: UUID,
        *,
        parsed: ParsedSkillPackage | None = None,
        target_check: Callable[[AsyncSession, UUID | None], Awaitable[None]] | None = None,
    ) -> SkillConfirmation:
        if parsed is None:
            package = await self.draft_package(session, principal.id, draft_id)
            parsed = (
                await SkillPackageParser().parse_async(package[0], filename=package[1]) if package is not None else None
            )
        draft = await session.scalar(
            select(SkillDraft)
            .where(SkillDraft.id == draft_id, SkillDraft.owner_id == principal.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if draft is None:
            raise AppError('skill_draft_not_found', '技能导入草稿不存在', 404)
        if draft.confirmed_info is not None:
            return SkillConfirmation(SkillInfo.model_validate(draft.confirmed_info), False)
        if draft.expires_at <= utcnow():
            raise AppError('skill_draft_expired', '技能导入草稿已过期', 409)
        if hashlib.sha256(draft.package_bytes).hexdigest() != draft.package_sha:
            raise AppError('skill_draft_changed', '技能导入草稿校验失败', 409)
        assert parsed is not None
        if parsed.parsed_hash != draft.parsed_hash:
            raise AppError('skill_draft_changed', '技能导入草稿校验失败', 409)
        await self._lock_slug(session, principal.id, parsed.slug)
        skill = await session.scalar(
            select(Skill).where(Skill.owner_id == principal.id, Skill.slug == parsed.slug).with_for_update()
        )
        self._require_upload_target(skill)
        require_capability(principal, 'skills', 'create' if skill is None else 'update')
        if target_check is not None:
            await target_check(session, skill.id if skill is not None else None)
        current = (
            await session.get(SkillRevision, skill.revision_id, options=(revision_columns(),))
            if skill is not None
            else None
        )
        if (
            (skill.id if skill else None) != draft.target_skill_id
            or (skill.version if skill else None) != draft.target_version
            or self._import_action(skill, current, parsed) != draft.action
        ):
            raise AppError('skill_version_conflict', '技能在预检后已变化，请重新导入确认', 409)
        if draft.action == 'unchanged' and skill is not None and current is not None:
            return SkillConfirmation(await self._confirm_result(session, draft, skill, current), False)
        created = skill is None
        revision_id = uuid4()
        if skill is None:
            skill = Skill(id=uuid4(), owner_id=principal.id, slug=parsed.slug, revision_id=revision_id)
            session.add(skill)
            await session.flush()
        else:
            skill.revision_id = revision_id
            skill.version += 1
            skill.updated_at = utcnow()
            if draft.action == 'restore':
                skill.deleted_at = None
                skill.status = 'enabled'
        revision = SkillRevision(
            id=revision_id,
            skill_id=skill.id,
            name=parsed.name,
            description=parsed.description,
            package_version=parsed.package_version,
            content=parsed.content,
            content_hash=parsed.content_hash,
            package_sha=draft.package_sha,
            package_bytes=draft.package_bytes,
            filename=draft.filename,
            file_count=parsed.file_count,
            total_bytes=parsed.total_bytes,
        )
        session.add(revision)
        return SkillConfirmation(await self._confirm_result(session, draft, skill, revision), created)

    @staticmethod
    async def _lock_slug(session: AsyncSession, owner_id: UUID, slug: str) -> None:
        # Row locks cover existing identities; this also serializes first installs.
        await session.execute(
            text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'), {'key': f'skill-import:{owner_id}:{slug}'}
        )

    @staticmethod
    def _require_upload_target(skill: Skill | None) -> None:
        if skill is not None and skill.source == 'builtin':
            raise AppError('builtin_skill_protected', '预制技能不能替换，请修改技能包中的名称标识后上传为个人技能', 403)

    @staticmethod
    def _import_action(
        skill: Skill | None, current: SkillRevision | None, parsed: ParsedSkillPackage
    ) -> SkillImportAction:
        if skill is None:
            return 'install'
        if skill.deleted_at is not None:
            return 'restore'
        if current is not None and current.content_hash == parsed.content_hash:
            return 'unchanged'
        return 'update'

    async def _confirm_result(
        self, session: AsyncSession, draft: SkillDraft, skill: Skill, revision: SkillRevision
    ) -> SkillInfo:
        await session.flush()
        info = self._info(skill, revision)
        draft.confirmed_skill_id = skill.id
        draft.confirmed_revision_id = revision.id
        draft.confirmed_info = info.model_dump(mode='json')
        # Immutable revisions own the package. The receipt retains its hashes and
        # original result, so replay never needs a second copy of the upload.
        draft.package_bytes = b''
        await session.flush()
        return info

    async def list_skills(
        self,
        session: AsyncSession,
        owner_id: UUID,
        *,
        page: int = 1,
        page_size: int = 20,
        search: str = '',
        status: SkillStatus | None = None,
        source: SkillCatalog | None = None,
    ) -> SkillPage:
        validate_search(search)
        platform = source == 'platform'
        if source == 'builtin' or (platform and status == 'disabled'):
            return SkillPage(items=[], total=0, page=page, page_size=page_size)
        selection = (
            _published_skill()
            if platform
            else and_(
                Skill.owner_id == owner_id,
                Skill.deleted_at.is_(None),
                Skill.revision_id == SkillRevision.id,
                Skill.source == 'upload',
            )
        )
        if not platform and status is not None:
            selection = and_(selection, Skill.status == status)
        query = (
            select(Skill, SkillRevision)
            .join(SkillRevision, SkillRevision.skill_id == Skill.id)
            .where(selection)
            .options(revision_columns())
        )
        if search:
            pattern = '%' + search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
            query = query.where(
                or_(
                    Skill.slug.ilike(pattern),
                    SkillRevision.name.ilike(pattern),
                    SkillRevision.description.ilike(pattern),
                )
            )
        total = await session.scalar(select(func.count()).select_from(query.with_only_columns(Skill.id).subquery()))
        rows = (
            await session.execute(query.order_by(Skill.slug, Skill.id).offset((page - 1) * page_size).limit(page_size))
        ).all()
        return SkillPage(
            items=[
                self._catalog_info(skill, revision) if platform else self._info(skill, revision)
                for skill, revision in rows
            ],
            total=total or 0,
            page=page,
            page_size=page_size,
        )

    async def delegable_metadata(self, session: AsyncSession, owner_id: UUID) -> list[ResourceSkillInfo]:
        # Deleted and disabled personal records can be explicitly rebound for restoration.
        rows = (
            await session.execute(
                select(Skill, SkillRevision)
                .join(SkillRevision, Skill.revision_id == SkillRevision.id)
                .options(revision_columns())
                .where(Skill.owner_id == owner_id)
                .order_by(Skill.slug, Skill.id)
            )
        ).all()
        return [self._resource_info(skill, revision, owner_id) for skill, revision in rows]

    async def available(self, session: AsyncSession, owner_id: UUID) -> list[SkillInfo]:
        rows = (
            await session.execute(
                select(Skill, SkillRevision)
                .join(SkillRevision, Skill.revision_id == SkillRevision.id)
                .options(revision_columns())
                .where(Skill.owner_id == owner_id, Skill.deleted_at.is_(None), Skill.status == 'enabled')
                .order_by(Skill.slug)
            )
        ).all()
        published = (
            await session.execute(
                select(Skill, SkillRevision)
                .join(SkillRevision, SkillRevision.id == Skill.platform_revision_id)
                .where(Skill.deleted_at.is_(None))
                .options(revision_columns())
                .order_by(Skill.slug, Skill.id)
            )
        ).all()
        return [self._info(skill, revision) for skill, revision in rows] + [
            self._catalog_info(skill, revision) for skill, revision in published
        ]

    @classmethod
    def _catalog_info(cls, skill: Skill, revision: SkillRevision) -> SkillInfo:
        info = cls._info(skill, revision)
        if skill.source == 'upload' and revision.id == skill.platform_revision_id:
            return info.model_copy(
                update={'slug': platform_skill_slug(skill.id), 'source': 'platform', 'status': 'enabled'}
            )
        return info

    async def platform_detail(self, session: AsyncSession, skill_id: UUID) -> tuple[SkillInfo, str]:
        row = (
            await session.execute(
                select(Skill, SkillRevision)
                .join(SkillRevision, SkillRevision.skill_id == Skill.id)
                .where(Skill.id == skill_id, Skill.source == 'upload', _published_skill())
                .options(revision_columns(content=True))
            )
        ).one_or_none()
        if row is None:
            raise AppError('skill_unavailable', '平台技能已下架或不可用', 404)
        skill, revision = row
        return self._catalog_info(skill, revision), revision.content

    async def apply_platform(
        self, session: AsyncSession, principal: Principal, skill_id: UUID, expected_version: int, reason: str
    ) -> SkillApplicationInfo:
        require_capability(principal, 'skills', 'platform_publish')
        skill, revision = await self._row(session, principal.id, skill_id, lock=True, content=True)
        if skill.version != expected_version:
            raise AppError('skill_version_conflict', '技能已更新，请刷新后重试', 409)
        self._require_publishable(skill, revision)
        if skill.platform_revision_id == revision.id:
            raise AppError('skill_already_published', '当前版本已上架', 409)
        existing = await session.scalar(
            select(SkillApplication).where(SkillApplication.skill_id == skill_id, SkillApplication.status == 'pending')
        )
        if existing is not None:
            if existing.revision_id == revision.id and existing.reason == reason:
                return self._application_info(existing, revision)
            raise AppError('skill_application_pending', '已有待审批申请，请在「我的上架申请」中撤回后重新提交', 409)
        application = SkillApplication(skill_id=skill_id, owner_id=principal.id, revision_id=revision.id, reason=reason)
        session.add(application)
        await session.flush()
        return self._application_info(application, revision)

    async def approval_updates(
        self, session: AsyncSession, principal: Principal, *, review: bool
    ) -> list[ApprovalUpdate]:
        require_capability(principal, 'skills', 'read')
        occurred_at = func.coalesce(SkillApplication.reviewed_at, SkillApplication.created_at)
        query = select(
            SkillApplication.id,
            SkillRevision.name.label('name'),
            SkillApplication.status,
            occurred_at.label('occurred_at'),
            SkillApplication.review_note,
        ).join(SkillRevision, SkillRevision.id == SkillApplication.revision_id)
        if review:
            require_capability(principal, 'skills', 'platform_review')
            query = query.where(SkillApplication.status == 'pending')
        else:
            query = query.where(
                SkillApplication.owner_id == principal.id,
                SkillApplication.status.in_(('approved', 'rejected')),
            )
        rows = await session.execute(query.order_by(occurred_at.desc(), SkillApplication.id).limit(20))
        return [ApprovalUpdate.model_validate(row) for row in rows]

    async def platform_applications(
        self, session: AsyncSession, actor: Principal, *, review: bool, offset: int, limit: int
    ) -> list[SkillApplicationInfo]:
        query = (
            select(SkillApplication, SkillRevision)
            .join(SkillRevision, SkillRevision.id == SkillApplication.revision_id)
            .options(revision_columns())
        )
        if review:
            require_capability(actor, 'skills', 'platform_review')
            query = query.order_by((SkillApplication.status == 'pending').desc())
        else:
            require_capability(actor, 'skills', 'read')
            query = query.where(SkillApplication.owner_id == actor.id)
        rows = await session.execute(
            query.order_by(SkillApplication.created_at.desc(), SkillApplication.id).offset(offset).limit(limit)
        )
        return [self._application_info(row, revision) for row, revision in rows]

    async def platform_application_content(
        self, session: AsyncSession, actor: Principal, application_id: UUID, *, review: bool
    ) -> str:
        application = await self._market_application(session, actor, application_id, review=review)
        revision = await self._application_revision(session, application, content=True)
        return revision.content

    async def platform_application_package(
        self, session: AsyncSession, actor: Principal, application_id: UUID
    ) -> tuple[str, bytes]:
        application = await self._market_application(session, actor, application_id, review=True)
        row = (
            await session.execute(
                select(SkillRevision.filename, SkillRevision.package_sha, SkillRevision.package_bytes).where(
                    SkillRevision.id == application.revision_id, SkillRevision.skill_id == application.skill_id
                )
            )
        ).one_or_none()
        if row is None:
            raise AppError('skill_revision_not_found', '技能修订不存在', 404)
        if hashlib.sha256(row.package_bytes).hexdigest() != row.package_sha:
            raise AppError('skill_package_integrity_error', '技能包完整性校验失败，请重新上传', 422)
        return row.filename, row.package_bytes

    async def finish_platform_application(
        self,
        session: AsyncSession,
        actor: Principal,
        application_id: UUID,
        *,
        status: Literal['approved', 'rejected', 'withdrawn'],
        note: str = '',
        load_applicant: Callable[[AsyncSession, UUID], Awaitable[Principal]] | None = None,
    ) -> SkillApplicationInfo:
        application = await self._market_application(session, actor, application_id, review=status != 'withdrawn')
        # Submit, review and lifecycle changes all serialize on the skill row first.
        skill = await session.get(Skill, application.skill_id, with_for_update=True, populate_existing=True)
        await session.refresh(application, with_for_update=True)
        if application.status != 'pending':
            raise AppError('skill_application_closed', '该申请已经处理', 409)
        revision = await self._application_revision(session, application, content=status == 'approved')
        if status == 'approved':
            if skill is None or skill.deleted_at is not None or skill.owner_id != application.owner_id:
                raise AppError('skill_unavailable', '技能已删除或归属已变化', 409)
            self._require_publishable(skill, revision)
            assert load_applicant is not None
            try:
                applicant = await load_applicant(session, application.owner_id)
            except AppError as error:
                if error.code != 'work_owner_unavailable':
                    raise
                raise AppError('skill_applicant_unavailable', '申请人账号已停用或删除', 409) from None
            if not has_capability(applicant, 'skills', 'platform_publish'):
                raise AppError('skill_applicant_forbidden', '申请人已失去技能上架权限', 409)
            skill.platform_revision_id = revision.id
            skill.version += 1
            skill.updated_at = utcnow()
        application.status, application.review_note = status, note
        application.reviewer_id, application.reviewed_at = actor.id, utcnow()
        await session.flush()
        return self._application_info(application, revision)

    @staticmethod
    def _require_publishable(skill: Skill, revision: SkillRevision) -> None:
        if skill.source != 'upload' or skill.status != 'enabled':
            raise AppError('platform_skill_package', '只能上架已启用的个人技能', 422)
        if len(revision.content.encode()) > MAX_SELECTION_BYTES:
            raise AppError('skill_context_too_long', '技能主文件超过32KiB', 422)

    @staticmethod
    async def _market_application(
        session: AsyncSession, actor: Principal, application_id: UUID, *, review: bool
    ) -> SkillApplication:
        require_capability(actor, 'skills', 'platform_review' if review else 'read')
        query = select(SkillApplication).where(SkillApplication.id == application_id)
        if not review:
            query = query.where(SkillApplication.owner_id == actor.id)
        application = await session.scalar(query)
        if application is None:
            raise AppError('skill_application_not_found', '上架申请不存在', 404)
        return application

    @staticmethod
    async def _application_revision(
        session: AsyncSession, application: SkillApplication, *, content: bool
    ) -> SkillRevision:
        revision = await session.get(
            SkillRevision, application.revision_id, options=(revision_columns(content=content),)
        )
        if revision is None or revision.skill_id != application.skill_id:
            raise AppError('skill_revision_not_found', '技能修订不存在', 404)
        return revision

    @staticmethod
    def _application_info(application: SkillApplication, revision: SkillRevision) -> SkillApplicationInfo:
        return SkillApplicationInfo(
            id=application.id,
            skill_id=application.skill_id,
            owner_id=application.owner_id,
            revision_id=revision.id,
            name=revision.name,
            package_version=revision.package_version,
            reason=application.reason,
            status=cast('SkillApplicationStatus', application.status),
            reviewer_id=application.reviewer_id,
            review_note=application.review_note,
            created_at=application.created_at,
            reviewed_at=application.reviewed_at,
        )

    @staticmethod
    async def _withdraw_pending_applications(session: AsyncSession, actor_id: UUID, skill_id: UUID, note: str) -> None:
        await session.execute(
            update(SkillApplication)
            .where(SkillApplication.skill_id == skill_id, SkillApplication.status == 'pending')
            .values(status='withdrawn', reviewer_id=actor_id, reviewed_at=utcnow(), review_note=note)
        )

    async def withdraw_platform(
        self, session: AsyncSession, principal: Principal, skill_id: UUID, expected_revision_id: UUID
    ) -> None:
        require_capability(principal, 'skills', 'platform_publish')
        query = select(Skill).where(
            Skill.id == skill_id, Skill.deleted_at.is_(None), Skill.platform_revision_id.is_not(None)
        )
        if not principal.is_admin:
            query = query.where(Skill.owner_id == principal.id)
        skill = await session.scalar(query.with_for_update().execution_options(populate_existing=True))
        if skill is None:
            raise AppError('skill_unavailable', '平台技能已下架', 404)
        if skill.platform_revision_id != expected_revision_id:
            raise AppError('skill_version_conflict', '技能已更新，请刷新后重试', 409)
        skill.platform_revision_id = None
        skill.version += 1
        skill.updated_at = utcnow()
        await self._withdraw_pending_applications(session, principal.id, skill.id, '技能已下架')

    async def _row(
        self,
        session: AsyncSession,
        owner_id: UUID,
        skill_id: UUID,
        *,
        lock: bool = False,
        include_deleted: bool = False,
        content: bool = False,
    ) -> tuple[Skill, SkillRevision]:
        query = select(Skill).where(Skill.id == skill_id, Skill.owner_id == owner_id)
        if not include_deleted:
            query = query.where(Skill.owner_id == owner_id, Skill.deleted_at.is_(None))
        if lock:
            query = query.with_for_update(of=Skill).execution_options(populate_existing=True)
        skill = await session.scalar(query)
        if skill is None:
            raise AppError('skill_not_found', '技能不存在', 404)
        revision = await session.get(SkillRevision, skill.revision_id, options=(revision_columns(content=content),))
        if revision is None:
            raise AppError('skill_not_found', '技能不存在', 404)
        return skill, revision

    async def access(
        self,
        session: AsyncSession,
        owner_id: UUID,
        skill_id: UUID,
        *,
        lock: bool = False,
        include_deleted: bool = False,
    ) -> SkillAccess:
        skill, _ = await self._row(session, owner_id, skill_id, lock=lock, include_deleted=include_deleted)
        assert skill.owner_id is not None
        return SkillAccess(skill.id, skill.owner_id, skill.version, skill.status)

    async def target(self, session: AsyncSession, owner_id: UUID, slug: str) -> UUID | None:
        return cast(
            'UUID | None', await session.scalar(select(Skill.id).where(Skill.owner_id == owner_id, Skill.slug == slug))
        )

    async def resource_info(
        self,
        session: AsyncSession,
        owner_id: UUID,
        skill_id: UUID,
        *,
        include_deleted: bool = False,
        receipt: SkillInfo | None = None,
    ) -> ResourceSkillInfo:
        skill, revision = await self._row(session, owner_id, skill_id, include_deleted=include_deleted)
        return self._resource_info(skill, revision, owner_id, receipt=receipt)

    @staticmethod
    def _resource_info(
        skill: Skill, revision: SkillRevision, owner_id: UUID, *, receipt: SkillInfo | None = None
    ) -> ResourceSkillInfo:
        info = receipt or SkillService._info(skill, revision)
        return ResourceSkillInfo(
            id=info.id,
            owner_id=owner_id,
            slug=info.slug,
            name=info.name,
            description=info.description,
            status='deleted' if skill.deleted_at is not None and receipt is None else info.status,
            resource_version=info.version,
            current_revision_id=info.revision_id,
            package_version=info.package_version,
            content_hash=info.content_hash,
            created_at=info.created_at,
            updated_at=info.updated_at,
        )

    async def resource_items(
        self, session: AsyncSession, owner_id: UUID, ids: list[UUID], *, after: tuple[datetime, UUID] | None, limit: int
    ) -> list[ResourceSkillInfo]:
        query = (
            select(Skill, SkillRevision)
            .outerjoin(SkillRevision, Skill.revision_id == SkillRevision.id)
            .options(revision_columns())
            .where(Skill.owner_id == owner_id, Skill.id.in_(ids), Skill.deleted_at.is_(None))
        )
        if after is not None:
            query = query.where(
                (Skill.created_at < after[0]) | ((Skill.created_at == after[0]) & (Skill.id < after[1]))
            )
        rows = await session.execute(query.order_by(Skill.created_at.desc(), Skill.id.desc()).limit(limit))
        result = []
        for skill, revision in rows:
            if revision is None:
                raise AppError('skill_not_found', '技能不存在', 404)
            result.append(self._resource_info(skill, revision, owner_id))
        return result

    async def revisions(
        self,
        session: AsyncSession,
        owner_id: UUID,
        skill_id: UUID,
        *,
        after: tuple[datetime, UUID] | None = None,
        limit: int = 101,
        revision_id: UUID | None = None,
    ) -> list[RevisionInfo]:
        skill, _ = await self._row(session, owner_id, skill_id)
        # Native immutable receipts carry release time. Personal builtin copies use their creation time.
        times = (
            select(
                SkillDraft.confirmed_revision_id.label('revision_id'),
                func.min(sql_cast(SkillDraft.confirmed_info['updated_at'].astext, DateTime(timezone=True))).label(
                    'released_at'
                ),
            )
            .where(
                SkillDraft.owner_id == owner_id,
                SkillDraft.confirmed_skill_id == skill_id,
                SkillDraft.confirmed_info.is_not(None),
            )
            .group_by(SkillDraft.confirmed_revision_id)
            .subquery()
        )
        released = func.coalesce(times.c.released_at, literal(skill.created_at, type_=DateTime(timezone=True)))
        query = (
            select(SkillRevision, released.label('released_at'))
            .outerjoin(times, times.c.revision_id == SkillRevision.id)
            .where(SkillRevision.skill_id == skill_id)
            .options(revision_columns())
        )
        if revision_id is not None:
            query = query.where(SkillRevision.id == revision_id)
        if after is not None:
            query = query.where((released < after[0]) | ((released == after[0]) & (SkillRevision.id < after[1])))
        rows = await session.execute(query.order_by(released.desc(), SkillRevision.id.desc()).limit(limit))
        return [self.revision_info(row, created_at) for row, created_at in rows]

    async def revision(self, session: AsyncSession, owner_id: UUID, skill_id: UUID, revision_id: UUID) -> RevisionInfo:
        found = await self.revisions(session, owner_id, skill_id, revision_id=revision_id, limit=1)
        if not found:
            raise AppError('skill_revision_not_found', '技能修订不存在', 404)
        return found[0]

    async def revision_content(
        self, session: AsyncSession, owner_id: UUID, skill_id: UUID, revision_id: UUID
    ) -> RevisionContent:
        info = await self.revision(session, owner_id, skill_id, revision_id)
        content = await session.scalar(
            select(SkillRevision.package_bytes).where(
                SkillRevision.skill_id == skill_id, SkillRevision.id == revision_id
            )
        )
        if content is None:
            raise AppError('skill_revision_not_found', '技能修订不存在', 404)
        return RevisionContent(info, content)

    @staticmethod
    def revision_info(row: SkillRevision, created_at: datetime) -> RevisionInfo:
        return RevisionInfo(
            id=row.id,
            skill_id=row.skill_id,
            name=row.name,
            description=row.description,
            package_version=row.package_version,
            content_hash=row.content_hash,
            package_sha=row.package_sha,
            filename=row.filename,
            file_count=row.file_count,
            total_bytes=row.total_bytes,
            created_at=created_at,
        )

    async def frozen_package(
        self, session: AsyncSession, owner_id: UUID, value: SkillRevisionValue
    ) -> ParsedSkillPackage:
        """Read only an authorized immutable revision, validating the entire archive."""
        await require_frozen_available(session, owner_id, SkillSelection((value,)))
        row = (
            await session.execute(
                select(SkillRevision.filename, SkillRevision.package_sha, SkillRevision.package_bytes).where(
                    SkillRevision.id == value.revision_id, SkillRevision.skill_id == value.skill_id
                )
            )
        ).one()
        if hashlib.sha256(row.package_bytes).hexdigest() != row.package_sha:
            raise AppError('skill_package_integrity_error', '技能包完整性校验失败，请重新上传', 422)
        parsed = await SkillPackageParser().parse_async(row.package_bytes, filename=row.filename)
        same_identity = platform_skill_id(value.slug) == value.skill_id or parsed.slug == value.slug
        if not same_identity or parsed.content_hash != value.content_hash or parsed.content != value.content:
            raise AppError('skill_package_integrity_error', '技能包与所选版本不一致，请重新上传', 422)
        return parsed

    async def get(
        self, session: AsyncSession, owner_id: UUID, skill_id: UUID, *, include_deleted: bool = False
    ) -> SkillInfo:
        skill, revision = await self._row(session, owner_id, skill_id, include_deleted=include_deleted)
        return self._info(skill, revision)

    async def content(self, session: AsyncSession, owner_id: UUID, skill_id: UUID) -> str:
        _, revision = await self._row(session, owner_id, skill_id, content=True)
        return revision.content

    async def set_status(
        self,
        session: AsyncSession,
        principal: Principal,
        skill_id: UUID,
        *,
        status: SkillStatus,
        expected_version: int,
        before_disable: Callable[[AsyncSession, str], Awaitable[None]] | None = None,
    ) -> SkillInfo:
        skill, revision = await self._row(session, principal.id, skill_id, lock=True)
        if skill.version != expected_version:
            raise AppError('skill_version_conflict', '技能已更新，请刷新后重试', 409)
        if status == 'disabled' and skill.status != status:
            if before_disable is not None:
                await before_disable(session, skill.slug)
            await self._withdraw_pending_applications(session, principal.id, skill.id, '技能已停用')
        skill.status, skill.version, skill.updated_at = status, skill.version + 1, utcnow()
        await session.flush()
        return self._info(skill, revision)

    async def remove(
        self,
        session: AsyncSession,
        principal: Principal,
        skill_id: UUID,
        *,
        reference_check: Callable[[AsyncSession, str], Awaitable[bool]],
    ) -> SkillInfo:
        skill, revision = await self._row(session, principal.id, skill_id, lock=True)
        if skill.source == 'builtin':
            raise AppError('builtin_skill_protected', '市场预制技能不能删除，可通过启用开关控制使用', 403)
        if skill.platform_revision_id is not None:
            raise AppError('platform_skill_published', '请先下架平台技能', 409)
        if await reference_check(session, skill.slug):
            raise AppError('skill_referenced', '技能仍有有效引用或进行中的调用', 409)
        await self._withdraw_pending_applications(session, principal.id, skill.id, '技能已删除')
        skill.deleted_at = skill.updated_at = utcnow()
        skill.version += 1
        await session.flush()
        return self._info(skill, revision)

    async def cleanup_expired(self, session: AsyncSession) -> int:
        ids = list(
            await session.scalars(
                select(SkillDraft.id)
                .where(SkillDraft.expires_at <= utcnow(), SkillDraft.confirmed_skill_id.is_(None))
                .order_by(SkillDraft.expires_at)
                .limit(100)
                .with_for_update(skip_locked=True)
            )
        )
        if ids:
            await session.execute(delete(SkillDraft).where(SkillDraft.id.in_(ids)))
        return len(ids)

    @staticmethod
    def _info(skill: Skill, revision: SkillRevision) -> SkillInfo:
        return SkillInfo(
            id=skill.id,
            slug=skill.slug,
            name=revision.name,
            description=revision.description,
            package_version=revision.package_version,
            version=skill.version,
            status=cast('SkillStatus', skill.status),
            source=cast("Literal['builtin', 'upload']", skill.source),
            revision_id=revision.id,
            content_hash=revision.content_hash,
            file_count=revision.file_count,
            total_bytes=revision.total_bytes,
            created_at=skill.created_at,
            updated_at=skill.updated_at,
            platform_revision_id=skill.platform_revision_id,
        )


def _validate_slugs(slugs: Sequence[str]) -> None:
    if len(slugs) > MAX_SELECTION or len(set(slugs)) != len(slugs):
        raise AppError('invalid_skill_selection', '最多选择五个不重复技能', 422)
    if any(not is_valid_slug(slug) for slug in slugs):
        raise AppError('invalid_skill_selection', '技能标识格式无效', 422)


async def require_available(session: AsyncSession, owner_id: UUID, slugs: Sequence[str]) -> None:
    """Check current availability under the same locks as status/deletion writers.

    A publication owns its frozen content, so a current revision's text or size
    must not affect the published selection's context or reservation.
    """
    _validate_slugs(slugs)
    await require_available_set(session, owner_id, slugs)


async def require_available_set(session: AsyncSession, owner_id: UUID, slugs: Sequence[str]) -> None:
    """Lock a union of independently validated selections in global slug order.

    This checks availability only; count/content limits belong to each Agent's
    selection and must not apply to a union of multiple frozen/current configs.
    """
    unique = sorted(set(slugs))
    if any(not is_valid_slug(slug) for slug in unique):
        raise AppError('invalid_skill_selection', '技能标识格式无效', 422)
    if not unique:
        return
    await _skill_selection_rows(session, owner_id, unique, content=False)


async def require_available_groups(session: AsyncSession, groups: dict[UUID, set[str]]) -> None:
    """Lock multiple owners in a stable order; a Work union never changes ownership."""
    for owner_id in sorted(groups, key=str):
        await require_available_set(session, owner_id, sorted(groups[owner_id]))


async def resolve_selection(session: AsyncSession, owner_id: UUID, slugs: Sequence[str]) -> SkillSelection:
    _validate_slugs(slugs)
    if not slugs:
        return SkillSelection()
    by_slug = await _skill_selection_rows(session, owner_id, slugs, content=True)
    values = tuple(
        SkillRevisionValue(skill.id, revision.id, slug, revision.name, revision.content_hash, revision.content)
        for slug in slugs
        for skill, revision in (by_slug[slug],)
    )
    if sum(len(value.content.encode()) for value in values) > MAX_SELECTION_BYTES:
        raise AppError('skill_context_too_long', '所选技能主文件合计超过32KiB', 422)
    return SkillSelection(values)


async def _skill_selection_rows(
    session: AsyncSession, owner_id: UUID, slugs: Sequence[str], *, content: bool
) -> dict[str, tuple[Skill, SkillRevision]]:
    platform_ids = {identifier for slug in slugs if (identifier := platform_skill_id(slug)) is not None}
    personal = {slug for slug in slugs if platform_skill_id(slug) is None}
    rows = (
        await session.execute(
            select(Skill, SkillRevision)
            .join(SkillRevision, SkillRevision.skill_id == Skill.id)
            .options(revision_columns(content=content))
            .where(
                Skill.deleted_at.is_(None),
                or_(
                    and_(
                        Skill.owner_id == owner_id,
                        Skill.slug.in_(personal),
                        Skill.status == 'enabled',
                        Skill.revision_id == SkillRevision.id,
                    ),
                    and_(Skill.id.in_(platform_ids), Skill.platform_revision_id == SkillRevision.id),
                ),
            )
            .order_by(Skill.slug, Skill.id)
            .with_for_update(read=True, of=Skill)
            .execution_options(populate_existing=True)
        )
    ).all()
    by_slug = {}
    for skill, revision in rows:
        if skill.id in platform_ids and skill.platform_revision_id == revision.id:
            by_slug[platform_skill_slug(skill.id)] = (skill, revision)
        if (
            skill.owner_id == owner_id
            and skill.slug in personal
            and skill.status == 'enabled'
            and skill.revision_id == revision.id
        ):
            by_slug[skill.slug] = (skill, revision)
    if len(by_slug) != len(slugs):
        raise AppError('skill_unavailable', '所选技能不存在或已停用', 422)
    return by_slug


async def require_frozen_available(session: AsyncSession, owner_id: UUID, selection: SkillSelection) -> None:
    """Check the actual frozen identity/revision, including explicitly bound legacy archives."""
    _validate_slugs([value.slug for value in selection.revisions])
    for value in sorted(selection.revisions, key=lambda item: item.slug):
        target = select(Skill).where(Skill.deleted_at.is_(None))
        if platform_skill_id(value.slug) == value.skill_id:
            target = target.where(Skill.id == value.skill_id, Skill.platform_revision_id.is_not(None))
        else:
            legacy = await session.get(SkillLegacyBinding, (owner_id, value.skill_id))
            personal_id = legacy.personal_skill_id if legacy else value.skill_id
            target = target.where(
                Skill.id == personal_id, Skill.owner_id == owner_id, Skill.slug == value.slug, Skill.status == 'enabled'
            )
        skill = await session.scalar(target.with_for_update(read=True).execution_options(populate_existing=True))
        revision = await session.get(SkillRevision, value.revision_id, options=(revision_columns(content=True),))
        if (
            skill is None
            or revision is None
            or revision.skill_id != value.skill_id
            or revision.content_hash != value.content_hash
            or revision.content != value.content
        ):
            raise AppError('skill_unavailable', '所选技能不存在或已停用', 422)
