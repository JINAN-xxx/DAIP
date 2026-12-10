"""Published announcements and approval updates for the notification center."""

from datetime import datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from daip.modules.operations.public import NoticeInfo, Page
from daip.shared.platform_permissions import has_capability

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from daip.modules.agents.public import AgentService
    from daip.modules.operations.public import OperationsService
    from daip.modules.skills.public import SkillService
    from daip.shared.principal import Principal


class ApprovalNotice(BaseModel):
    id: str
    title: str
    content: str
    module: Literal['agents', 'skills']
    view: Literal['review', 'mine']
    occurred_at: datetime


class PublishedNoticePage(Page[NoticeInfo]):
    approvals: list[ApprovalNotice] = Field(default_factory=list)


class PublishedNotices:
    def __init__(self, operations: 'OperationsService', agents: 'AgentService', skills: 'SkillService') -> None:
        self.operations = operations
        self.agents = agents
        self.skills = skills

    async def read(
        self,
        session: 'AsyncSession',
        principal: 'Principal',
        *,
        page: int,
        page_size: int,
        include_approvals: bool,
    ) -> PublishedNoticePage:
        notices = await self.operations.published_notices(session, principal, page=page, page_size=page_size)
        output = PublishedNoticePage.model_validate(notices, from_attributes=True)
        if include_approvals:
            output.approvals = await _approval_notices(session, principal, self.agents, self.skills)
        return output


async def _approval_notices(
    session: 'AsyncSession', principal: 'Principal', agents: 'AgentService', skills: 'SkillService'
) -> list[ApprovalNotice]:
    notices = []
    modules: tuple[Literal['agents', 'skills'], ...] = ('agents', 'skills')
    status_labels = {'pending': '待审批', 'approved': '已通过', 'rejected': '已驳回'}
    for module in modules:
        if not has_capability(principal, module):
            continue
        service = agents if module == 'agents' else skills
        label = '智能助手' if module == 'agents' else '技能'
        permission = 'plaza_review' if module == 'agents' else 'platform_review'
        updates = await service.approval_updates(session, principal, review=False)
        if has_capability(principal, module, permission):
            updates.extend(await service.approval_updates(session, principal, review=True))
        for item in updates:
            review = item.status == 'pending'
            notices.append(
                ApprovalNotice(
                    id=f'approval:{module}:{item.id}:{item.status}',
                    title=f'{label}上架{status_labels[item.status]}',
                    content=item.name
                    if review or not item.review_note
                    else f'{item.name}。审批意见：{item.review_note}',
                    module=module,
                    view='review' if review else 'mine',
                    occurred_at=item.occurred_at,
                )
            )
    return sorted(notices, key=lambda notice: (notice.occurred_at, notice.id), reverse=True)
