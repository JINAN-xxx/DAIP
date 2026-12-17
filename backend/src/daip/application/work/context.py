"""Shared platform services and immutable policy used by workspace execution."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from uuid import UUID

from daip.application.execution.admission import RunAdmission
from daip.application.files.inputs import FileInputService
from daip.application.files.objects import FileObjects
from daip.application.files.queries import FileQueries
from daip.infrastructure.database import Database
from daip.infrastructure.sandbox import SandboxFactory
from daip.modules.billing.public import UsageService
from daip.modules.files.public import FileService, WorkspaceReader
from daip.modules.identity.public import IdentityService
from daip.modules.models.public import ModelService, SummaryPolicy
from daip.modules.search.public import WebSearch
from daip.modules.skills.public import SkillService
from daip.modules.work.public import WorkAgentStore, WorkspaceAgentKernel
from daip.runtime.runs import RunStore
from daip.shared.time import PLATFORM_TIMEZONE

WORKSPACE_TIMEZONE = PLATFORM_TIMEZONE


@dataclass(frozen=True)
class WorkspacePolicy:
    run_seconds: int = 600
    model_calls: int = 16
    tool_calls: int = 24
    web_search_calls: int = 6
    max_input_bytes: int = 100 * 1024 * 1024
    input_tokens: int | None = None
    summary: SummaryPolicy = field(default_factory=SummaryPolicy)
    sandbox_image: str = ''
    sandbox_max_concurrent: int = 4


@dataclass
class WorkAgentContext:
    database: Database
    identity: IdentityService
    models: ModelService
    skills: SkillService
    usage: UsageService
    runs: RunStore
    admission: RunAdmission
    files: FileService
    objects: FileObjects
    queries: FileQueries
    inputs: FileInputService
    tasks: WorkAgentStore
    kernel: WorkspaceAgentKernel
    sandbox: SandboxFactory
    reader: WorkspaceReader
    policy: WorkspacePolicy
    model_executor: Callable[[UUID], Awaitable[None]] | None = None
    checkpoint_cleanup: Callable[[str], Awaitable[None]] | None = None
    web_search: WebSearch | None = None
