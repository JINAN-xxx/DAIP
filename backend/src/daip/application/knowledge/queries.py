"""Application-scoped KB collections apply current domain/source ACLs before pagination."""

from datetime import datetime
from http import HTTPStatus
from typing import TYPE_CHECKING
from uuid import UUID

from daip.application.access import CallerContext, ResourceAccessService
from daip.infrastructure.database import Database
from daip.modules.files.public import FileInfo
from daip.modules.knowledge.public import BaseInfo, DocumentInfo, FolderInfo, KnowledgeService
from daip.shared.errors import AppError

if TYPE_CHECKING:
    from daip.application.knowledge.documents import KnowledgeDocuments


class KnowledgeQueries:
    def __init__(self, database: Database, knowledge: KnowledgeService, access: ResourceAccessService) -> None:
        self.database, self.knowledge, self.access = database, knowledge, access
        self.document_workflows: KnowledgeDocuments | None = None

    async def get(self, caller: CallerContext, base_id: UUID) -> BaseInfo:
        async with self.database.sessions.begin() as session:
            await self.access.require(session, caller, 'knowledge_base', base_id, 'read', lock=False)
            return await self.knowledge.detail(session, self.access.personal(caller.principal), base_id)

    async def page(self, caller: CallerContext, after: tuple[datetime, UUID] | None, limit: int) -> list[BaseInfo]:
        async with self.database.sessions.begin() as session:
            caller = await self.access.current(session, caller, 'knowledge:read')
            grants = await self.access.readable_grants(session, caller, 'knowledge_base')
            base_ids = {grant.resource_id for grant in grants}
            principal = self.access.personal(caller.principal)
            items: list[BaseInfo] = []
            while base_ids and len(items) < limit:
                positions = await self.knowledge.base_positions(session, base_ids, after=after, limit=limit)
                for _, base_id in positions:
                    try:
                        await self.access.require(session, caller, 'knowledge_base', base_id, 'read', lock=False)
                        items.append(await self.knowledge.detail(session, principal, base_id))
                    except AppError as error:
                        if error.status_code != HTTPStatus.NOT_FOUND:
                            raise
                    if len(items) == limit:
                        break
                if len(positions) < limit:
                    break
                after = positions[-1]
            return items

    async def folders(
        self, caller: CallerContext, base_id: UUID, after: tuple[datetime, UUID] | None, limit: int
    ) -> list[FolderInfo]:
        async with self.database.sessions.begin() as session:
            await self.access.require(session, caller, 'knowledge_base', base_id, 'read', lock=False)
            return await self.knowledge.folders(
                session, self.access.personal(caller.principal), base_id, after=after, limit=limit
            )

    async def folder(self, caller: CallerContext, base_id: UUID, folder_id: UUID) -> FolderInfo:
        async with self.database.sessions.begin() as session:
            await self.access.require(session, caller, 'knowledge_base', base_id, 'read', lock=False)
            result = await self.knowledge.authorize_folder(session, base_id, folder_id)
            assert result is not None
            return result

    async def documents(
        self, caller: CallerContext, base_id: UUID, after: tuple[datetime, UUID] | None, limit: int
    ) -> list[DocumentInfo]:
        async with self.database.sessions.begin() as session:
            await self.access.require(session, caller, 'knowledge_base', base_id, 'read', lock=False)
            return await self.knowledge.materials.resource_document_page(
                session, self.access.personal(caller.principal), base_id, after=after, limit=limit
            )

    async def download(self, caller: CallerContext, base_id: UUID, document_id: UUID) -> tuple[FileInfo, bytes]:
        async with self.database.sessions.begin() as session:
            await self.access.require(session, caller, 'knowledge_base', base_id, 'read', lock=False)
            principal = self.access.personal(caller.principal)
            file = await self.knowledge.materials.require_document_source(session, principal, base_id, document_id)
            ticket = await self.knowledge.files.read_ticket(session, principal, file.id)
        content = await self.knowledge.files.read_content(ticket)
        async with self.database.sessions.begin() as session:
            await self.access.require(session, caller, 'knowledge_base', base_id, 'read', lock=False)
            await self.knowledge.materials.require_document_source(session, principal, base_id, document_id)
        return file, content

    async def preview(self, caller: CallerContext, base_id: UUID, document_id: UUID) -> dict[str, object]:
        assert self.document_workflows is not None
        async with self.database.sessions.begin() as session:
            await self.access.require(session, caller, 'knowledge_base', base_id, 'read', lock=False)
        result = await self.document_workflows.preview(self.access.personal(caller.principal), base_id, document_id)
        async with self.database.sessions.begin() as session:
            await self.access.require(session, caller, 'knowledge_base', base_id, 'read', lock=False)
            await self.knowledge.materials.require_document_source(
                session, self.access.personal(caller.principal), base_id, document_id
            )
        return result
