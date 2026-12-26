"""SDK-independent interfaces between task execution and its Agent adapter."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from daip.modules.models.public import AgentModelMessage, ModelToolCall
from daip.modules.work.agent_contracts import ApprovalDecision, WorkQuestion


@dataclass(frozen=True)
class ModelTurn:
    run_id: UUID
    content: str
    tool_calls: tuple[ModelToolCall, ...] = ()
    reasoning: str = ''
    closing: bool = False


@dataclass(frozen=True)
class ToolApproval:
    checkpoint_id: str
    actions: dict[str, dict[str, object]]


@dataclass(frozen=True)
class QuestionPause:
    checkpoint_id: str
    prompt: WorkQuestion


@dataclass(frozen=True)
class AgentKernelOutcome:
    text: str
    checkpoint_id: str | None
    waiting_input: bool
    plan: tuple[dict[str, object], ...]
    approval: ToolApproval | None = None
    question: QuestionPause | None = None


ModelInvoker = Callable[[tuple[AgentModelMessage, ...], tuple[dict[str, object], ...], str, str], Awaitable[ModelTurn]]
ToolInvoker = Callable[[str, dict[str, object], str], Awaitable[dict[str, object]]]
ToolContextWriter = Callable[[str, tuple[AgentModelMessage, ...], tuple[dict[str, object], ...]], None]
ToolAvailability = Callable[[str], bool]
ProgressWriter = Callable[[tuple[dict[str, object], ...]], Awaitable[None]]
CheckpointWriter = Callable[[str], Awaitable[None]]


def valid_work_summary(content: str) -> bool:
    value = content.replace('\\n', '\n').strip()
    prefix = 'Here is a summary of the conversation to date:'
    while value.startswith(prefix):
        value = value[len(prefix) :].strip()
    return bool(value) and value not in {
        'Previous conversation was too long to summarize.',
        'No previous conversation history.',
    }


class WorkspaceAgentKernel(Protocol):
    async def run(  # noqa: PLR0913 - immutable task settings and native execution callbacks
        self,
        *,
        task_id: UUID,
        checkpoint_id: str | None,
        message: str | None,
        message_id: UUID,
        system_prompt: str,
        skill_texts: dict[str, str],
        code_enabled: bool,
        invoke_model: ModelInvoker,
        invoke_tool: ToolInvoker,
        write_progress: ProgressWriter,
        write_checkpoint: CheckpointWriter,
        input_budget: int | None,
        trigger_tokens: int,
        keep_tokens: int,
        web_search_enabled: bool = False,
        write_tool_context: ToolContextWriter | None = None,
        execution_instructions: str = '',
        tool_available: ToolAvailability | None = None,
        should_close: Callable[[], bool] | None = None,
        admit_batch: Callable[[tuple[str, ...]], int] | None = None,
        approval_tools: frozenset[str] = frozenset(),
        approval_decisions: dict[str, ApprovalDecision] | None = None,
        user_answer: dict[str, object] | None = None,
        sandbox_decision: ApprovalDecision | None = None,
    ) -> AgentKernelOutcome: ...
