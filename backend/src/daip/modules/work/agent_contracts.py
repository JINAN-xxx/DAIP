"""Public values for goal-driven workspace tasks and their observable execution facts."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from daip.modules.work.base import Input, Version, safe_text
from daip.modules.work.facts import visible_work_text

MAX_PLAN_DISPLAY_CHARS = 2000
MAX_APPROVAL_ACTIONS = 100
MIN_QUESTION_CHOICES = 2

ExecutionState = Literal[
    'idle',
    'queued',
    'running',
    'waiting_sandbox',
    'waiting_input',
    'waiting_approval',
    'paused',
    'completed',
    'failed',
    'cancelled',
]
ApprovalMode = Literal['confirm', 'auto']
ApprovalDecision = Literal['approve', 'reject']

PlanStatus = Literal['pending', 'in_progress', 'completed']
StepStatus = Literal['pending', 'running', 'succeeded', 'completed', 'failed', 'unknown', 'cancelled']


class WorkModelConfiguration(Input):
    model_id: UUID
    skill_slugs: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(default_factory=list, max_length=5)

    @field_validator('skill_slugs')
    @classmethod
    def unique_skills(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError('技能不能重复')
        return value


class AgentTaskConfiguration(WorkModelConfiguration):
    approval_mode: ApprovalMode = 'confirm'


class CreateAgentTask(AgentTaskConfiguration):
    goal: Annotated[str, Field(max_length=32000)] = ''
    file_ids: list[UUID] = Field(default_factory=list, max_length=20)
    client_request_id: UUID

    @field_validator('goal')
    @classmethod
    def text(cls, value: str) -> str:
        return safe_text(value).strip()

    @field_validator('file_ids')
    @classmethod
    def unique_files(cls, value: list[UUID]) -> list[UUID]:
        if len(value) != len(set(value)):
            raise ValueError('文件不能重复')
        return value


class UpdateAgentTask(Input):
    expected_version: Version
    title: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    goal: Annotated[str, Field(min_length=1, max_length=32000)] | None = None
    status: Literal['active', 'completed', 'archived'] | None = None
    model_id: UUID | None = None
    approval_mode: ApprovalMode | None = None
    skill_slugs: list[Annotated[str, Field(min_length=1, max_length=100)]] | None = Field(default=None, max_length=5)

    @model_validator(mode='after')
    def values_present(self) -> 'UpdateAgentTask':
        for key in self.model_fields_set - {'expected_version'}:
            if getattr(self, key) is None:
                raise ValueError('字段不能为 null')
        for key in ('title', 'goal'):
            value = getattr(self, key)
            if value is not None:
                value = safe_text(value).strip()
                if not value:
                    raise ValueError('文本不能为空')
                setattr(self, key, value)
        if self.skill_slugs is not None and len(self.skill_slugs) != len(set(self.skill_slugs)):
            raise ValueError('技能不能重复')
        return self


class DecideWorkApproval(Input):
    step_id: UUID
    scope: Literal['action', 'sandbox_turn'] = 'action'
    decisions: dict[Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')], ApprovalDecision] = Field(
        min_length=1, max_length=MAX_APPROVAL_ACTIONS
    )

    @model_validator(mode='after')
    def consistent_scope(self) -> 'DecideWorkApproval':
        if self.scope == 'sandbox_turn' and len(set(self.decisions.values())) != 1:
            raise ValueError('本轮沙盒授权须采用同一决定')
        return self


class WorkQuestion(Input):
    """A model may ask for input or a decision, never for permission to use a tool."""

    question: str = Field(min_length=1, max_length=500)
    kind: Literal['input', 'choice', 'plan'] = 'input'
    options: list[Annotated[str, Field(min_length=1, max_length=160)]] = Field(default_factory=list, max_length=6)
    multiple: bool = Field(default=False, strict=True)
    recommended: str = Field(default='', max_length=160, description='推荐项原文，仅用于 choice')
    reason: str = Field(default='', max_length=500, description='已有依据、决策影响和推荐理由')
    steps: list[Annotated[str, Field(min_length=1, max_length=240)]] = Field(default_factory=list, max_length=8)

    @model_validator(mode='after')
    def check_question(self) -> 'WorkQuestion':
        self.question = safe_text(self.question).strip()
        self.reason = safe_text(self.reason).strip()
        self.recommended = safe_text(self.recommended).strip()
        self.options = [safe_text(v).strip() for v in self.options]
        self.steps = [safe_text(v).strip() for v in self.steps]
        if not self.question or '' in self.options or '' in self.steps:
            raise ValueError('问题、选项和步骤不能为空')
        if self.kind == 'choice':
            if len(set(self.options)) != len(self.options) or len(self.options) < MIN_QUESTION_CHOICES:
                raise ValueError('请提供至少两个不同选项')
            if self.recommended and (self.recommended not in self.options or not self.reason):
                raise ValueError('推荐项须来自选项并说明理由')
        elif self.options or self.multiple or self.recommended:
            raise ValueError('仅选择题可以指定选项')
        if (self.kind == 'plan') != bool(self.steps):
            raise ValueError('请仅为计划确认提供具体步骤')
        return self

    def history_text(self) -> str:
        # Preserve what was offered once the interactive card has left the composer.
        parts = [self.question]
        if self.reason:
            parts.append(self.reason)
        if self.options:
            parts.append('可选方案：' + '、'.join(self.options))
        if self.steps:
            parts.append('\n'.join(f'{i}. {step}' for i, step in enumerate(self.steps, 1)))
        return '\n\n'.join(parts)


class AnswerWorkQuestion(Input):
    step_id: UUID
    text: str = Field(default='', max_length=4000)
    choices: list[Annotated[str, Field(min_length=1, max_length=160)]] = Field(default_factory=list, max_length=6)
    confirm_plan: bool = Field(default=False, strict=True)

    @model_validator(mode='after')
    def check_answer(self) -> 'AnswerWorkQuestion':
        self.text = safe_text(self.text).strip()
        if not (self.text or self.choices or self.confirm_plan):
            raise ValueError('请填写回复或选择方案')
        if self.confirm_plan and (self.text or self.choices):
            raise ValueError('修改计划时不能同时确认原计划')
        if len(set(self.choices)) != len(self.choices):
            raise ValueError('选项不能重复')
        for choice in self.choices:
            safe_text(choice)
        return self

    def matches(self, question: WorkQuestion) -> bool:
        return (
            (not self.confirm_plan or question.kind == 'plan')
            and (question.multiple or len(self.choices) <= 1)
            and set(self.choices).issubset(question.options)
        )

    def display(self) -> str:
        if self.confirm_plan:
            return '按此计划继续'
        return ' · '.join(item for item in [*self.choices, self.text] if item)


class AgentTurn(Input):
    client_request_id: UUID
    expected_version: Version
    message: Annotated[str, Field(max_length=32000)] = ''
    file_ids: list[UUID] = Field(default_factory=list, max_length=20)
    resume: bool = Field(default=False, strict=True)
    skill_slugs: list[Annotated[str, Field(min_length=1, max_length=100)]] | None = Field(default=None, max_length=5)

    approval: DecideWorkApproval | None = None
    answer: AnswerWorkQuestion | None = None

    @model_validator(mode='after')
    def valid_turn(self) -> 'AgentTurn':
        self.message = safe_text(self.message).strip()
        if self.skill_slugs is not None:
            if self.resume:
                raise ValueError('继续执行时沿用原有技能')
            if len(self.skill_slugs) != len(set(self.skill_slugs)):
                raise ValueError('技能不能重复')
        if self.answer is not None and (not self.resume or self.file_ids or self.approval is not None):
            raise ValueError('回答问题时须沿用原任务且不能同时授权操作')
        if self.approval is not None and (not self.resume or self.file_ids):
            raise ValueError('确认操作时须沿用原任务资料和配置')
        if self.resume and self.message:
            raise ValueError('继续执行时不应重复发送消息')
        if not self.resume and not self.message:
            raise ValueError('请输入本次要求')
        if len(self.file_ids) != len(set(self.file_ids)):
            raise ValueError('文件不能重复')
        return self


class WorkPlanItem(Input):
    content: Annotated[str, Field(min_length=1, max_length=MAX_PLAN_DISPLAY_CHARS)]
    status: PlanStatus

    @field_validator('content', mode='before')
    @classmethod
    def safe_display(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        visible = visible_work_text(value)
        return visible[: MAX_PLAN_DISPLAY_CHARS - 1] + '…' if len(visible) > MAX_PLAN_DISPLAY_CHARS else visible


class WorkInputInfo(Input):
    file_id: UUID
    name: str
    version: int
    size: int
    mime: str
    sha256: str
    file_version: int
    acl_version: int
    created_at: datetime


class WorkStepInfo(Input):
    id: UUID
    run_id: UUID
    action_id: str
    kind: str
    name: str
    status: StepStatus
    summary: str
    details: dict[str, object]
    result: dict[str, object] | None
    created_at: datetime
    updated_at: datetime


class WorkArtifactInfo(Input):
    id: UUID
    run_id: UUID
    file_id: UUID
    name: str
    logical_path: str
    version: int
    size: int
    mime: str
    sha256: str
    validation: dict[str, object]
    preview_file_id: UUID | None
    created_at: datetime
    url: str
    preview_url: str | None


class WorkSandboxInfo(Input):
    id: UUID
    task_id: UUID | None
    run_id: UUID
    attempt_id: UUID
    sandbox_id: str | None
    image: str
    status: str
    expires_at: datetime
    created_at: datetime
    updated_at: datetime
    error: str | None


class WorkWorkspaceState(Input):
    sequence: int = Field(ge=0, strict=True)
    files: list[dict[str, object]]
    failed_operations: list[str]
    run_id: UUID


class WorkModelOption(Input):
    id: UUID
    name: str
    max_output_tokens: int


class WorkSkillOption(Input):
    slug: str
    name: str
    description: str
    version: int


class WorkOptions(Input):
    models: list[WorkModelOption]
    skills: list[WorkSkillOption]
    can_execute_code: bool
    sandbox_available: bool
