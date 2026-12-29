"""Project accepted skills and observed tool results onto their chat messages."""

from collections import defaultdict
from typing import TYPE_CHECKING

from pydantic import ValidationError
from sqlalchemy import func, select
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
    counts = (
        select(
            WorkStep.run_id,
            func.count().label('steps'),
            func.count().filter(WorkStep.kind == 'tool').label('tools'),
        )
        .where(WorkStep.task_id == detail.id)
        .group_by(WorkStep.run_id)
        .subquery()
    )
    metadata = await session.execute(
        select(Run.id, Run.payload['skills'], Run.payload['resume'], counts.c.steps, counts.c.tools)
        .outerjoin(counts, counts.c.run_id == Run.id)
        .where(
            Run.id.in_(run_ids),
            Run.owner_id == detail.owner_id,
            Run.resource_id == detail.id,
            Run.resource_type == 'work_agent',
        )
    )
    by_run = {key: (skills, resume, steps, tools) for key, skills, resume, steps, tools in metadata.tuples()}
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
    attributed: set[UUID] = set()
    for message in detail.messages:
        if message.run_id is None:
            continue
        frozen, resume, steps, tools = by_run.get(message.run_id, (None, False, 0, 0))
        # A continuation can have just an assistant message or include a user's answer.
        if message.role == 'assistant':
            message.resumed = resume is True
            message.step_count = steps or 0
            message.tool_count = tools or 0
            message.web_sources = list(web_sources[message.run_id].values())
        if message.run_id not in attributed:
            message.skill_snapshots = _skill_snapshots(frozen, loaded_skills[message.run_id])
            attributed.add(message.run_id)
