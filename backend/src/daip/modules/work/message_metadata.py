"""Project accepted skills and observed tool results onto their chat messages."""

from collections import defaultdict
from typing import TYPE_CHECKING

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from daip.modules.search.public import WebSearchSource
from daip.modules.work.contracts import TaskDetail, WorkSkillSnapshot, WorkWebSource
from daip.modules.work.orm import WorkStep
from daip.runtime.orm import Run

if TYPE_CHECKING:
    from uuid import UUID

SUCCESS_STATUSES = ('succeeded', 'completed')


def _skill_snapshots(frozen: object, loaded: set[str]) -> list[WorkSkillSnapshot]:
    snapshots: list[WorkSkillSnapshot] = []
    if not isinstance(frozen, list):
        return snapshots
    for item in frozen:
        if not isinstance(item, dict):
            continue
        try:
            snapshot = WorkSkillSnapshot.model_validate({key: item.get(key) for key in ('slug', 'name', 'revision_id')})
        except ValidationError:
            continue
        snapshot.loaded = snapshot.slug in loaded
        snapshots.append(snapshot)
    return snapshots


async def assign_message_metadata(session: AsyncSession, detail: TaskDetail) -> None:
    run_ids = {message.run_id for message in detail.messages if message.run_id is not None}
    if not run_ids:
        return
    skills = await session.execute(
        select(Run.id, Run.payload['skills']).where(
            Run.id.in_(run_ids),
            Run.owner_id == detail.owner_id,
            Run.resource_id == detail.id,
            Run.resource_type == 'work_agent',
        )
    )
    by_run = dict(skills.tuples().all())
    tool_results = await session.execute(
        select(WorkStep.run_id, WorkStep.name, WorkStep.result['data'])
        .where(
            WorkStep.task_id == detail.id,
            WorkStep.run_id.in_(by_run),
            WorkStep.kind == 'tool',
            WorkStep.name.in_(('load_skill', 'web_search')),
            WorkStep.status.in_(SUCCESS_STATUSES),
        )
        .order_by(WorkStep.created_at, WorkStep.id)
    )
    loaded_skills: defaultdict[UUID, set[str]] = defaultdict(set)
    web_sources: defaultdict[UUID, dict[str, WorkWebSource]] = defaultdict(dict)
    for run_id, name, data in tool_results.tuples():
        if not isinstance(data, dict):
            continue
        if name == 'load_skill':
            loaded_skills[run_id].add(str(data.get('name', '')))
            continue
        results = data.get('results')
        if not isinstance(results, list):
            continue
        for item in results:
            try:
                source = WebSearchSource.model_validate(item)
            except ValidationError:
                continue
            web_sources[run_id].setdefault(
                source.url, WorkWebSource(title=source.title, url=source.url, site_name=source.site_name)
            )
    for message in detail.messages:
        if message.run_id is None:
            continue
        # Sequence places the user message first. A continuation has only its assistant message.
        frozen = by_run.pop(message.run_id, None)
        message.skill_snapshots = _skill_snapshots(frozen, loaded_skills[message.run_id])
        if message.role == 'assistant':
            message.web_sources = list(web_sources[message.run_id].values())
