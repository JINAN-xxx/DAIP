from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from daip.modules.skills.public import SkillSlug
from daip.shared.numbers import MAX_SAFE_INTEGER

MAX_HISTORY_BYTES = 64 * 1024


def safe_text(value: str) -> str:
    if '\x00' in value:
        raise ValueError('NUL is not allowed')
    try:
        value.encode('utf-8')
    except UnicodeError as error:
        raise ValueError('Valid UTF-8 is required') from error
    return value


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default='', max_length=500)
    model_id: UUID
    system_prompt: str = Field(default='', max_length=32000)
    welcome_message: str = Field(default='', max_length=2000)
    skill_slugs: list[SkillSlug] = Field(default_factory=list, max_length=5)
    knowledge_base_ids: list[UUID] = Field(default_factory=list, max_length=20)
    knowledge_top_k: int = Field(default=8, strict=True, ge=1, le=15)
    application_id: UUID | None = None
    temperature: float = Field(default=0.7, strict=True, ge=0, le=2, allow_inf_nan=False)
    max_tokens: int = Field(default=2048, strict=True, ge=1, le=MAX_SAFE_INTEGER)

    @field_validator('name', 'description', 'system_prompt', 'welcome_message')
    @classmethod
    def text(cls, value: str) -> str:
        return safe_text(value)

    @model_validator(mode='after')
    def unique_selections(self) -> 'AgentConfig':
        if (
            not self.name.strip()
            or len(set(self.skill_slugs)) != len(self.skill_slugs)
            or len(set(self.knowledge_base_ids)) != len(self.knowledge_base_ids)
        ):
            raise ValueError('Name and unique selections are required')
        return self

    def execution_config(self) -> dict[str, object]:
        return self.model_dump(exclude={'name', 'description', 'welcome_message'})


class AgentCreate(AgentConfig):
    client_request_id: UUID | None = None


class AgentKnowledgeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    knowledge_base_ids: list[UUID] = Field(min_length=1, max_length=20)

    @field_validator('knowledge_base_ids')
    @classmethod
    def unique_bases(cls, value: list[UUID]) -> list[UUID]:
        if len(value) != len(set(value)):
            raise ValueError('Knowledge selections must be unique')
        return value


class AgentUpdate(AgentConfig):
    expected_version: int = Field(strict=True, ge=1)


class VersionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(strict=True, ge=1)


class PlazaPublishRequest(VersionRequest):
    department_id: UUID | None = None
    allow_knowledge: bool = Field(default=False, strict=True)
    allow_source_display: bool = Field(default=False, strict=True)
    reason: str = Field(min_length=1, max_length=500)

    @field_validator('reason')
    @classmethod
    def application_reason(cls, value: str) -> str:
        value = safe_text(value.strip())
        if not value:
            raise ValueError('请填写申请理由')
        return value


class PlazaConfig(AgentConfig):
    department_id: UUID | None = None
    allow_knowledge: bool = Field(default=False, strict=True)
    allow_source_display: bool = Field(default=False, strict=True)

    def assistant_config(self) -> AgentConfig:
        return AgentConfig.model_validate(self.model_dump(include=set(AgentConfig.model_fields)))

    def includes(self, department_id: UUID | None) -> bool:
        return self.department_id is None or self.department_id == department_id


class PlazaDepartment(BaseModel):
    id: UUID
    name: str


PlazaApplicationStatus = Literal['pending', 'approved', 'rejected', 'withdrawn']


class PlazaApplicationInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    agent_id: UUID
    owner_id: UUID
    owner_name: str = ''
    owner_username: str = ''
    config: PlazaConfig
    agent_version: int
    reason: str
    status: PlazaApplicationStatus
    reviewer_id: UUID | None
    reviewer_name: str = ''
    reviewer_username: str = ''
    review_note: str
    created_at: datetime
    reviewed_at: datetime | None
    model_name: str | None = None
    knowledge_base_names: dict[UUID, str] = Field(default_factory=dict)


class PlazaDecision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    approve: bool = Field(strict=True)
    department_id: UUID | None
    note: str = Field(default='', max_length=500)

    @model_validator(mode='after')
    def rejection_reason(self) -> 'PlazaDecision':
        if not self.approve and not self.note.strip():
            raise ValueError('请填写驳回原因')
        safe_text(self.note)
        return self


class AgentInfo(AgentConfig):
    id: UUID
    owner_id: UUID
    version: int
    status: Literal['enabled', 'disabled']
    created_at: datetime
    updated_at: datetime
    plaza_version: int | None = None
    plaza_department_id: UUID | None = None
    plaza_allow_source_display: bool = False

    @property
    def enabled(self) -> bool:
        return self.status == 'enabled'

    @property
    def configuration(self) -> AgentConfig:
        return AgentConfig.model_validate(self.model_dump(include=set(AgentConfig.model_fields)))


class AgentPage(BaseModel):
    items: list[AgentInfo]
    total: int
    page: int
    page_size: int


class AgentSummary(BaseModel):
    id: UUID
    name: str
    description: str


class PlazaAssistant(AgentSummary):
    welcome_message: str
    plaza_version: int = Field(strict=True, ge=1)
    can_start: bool = True


class PlazaAssistantPage(BaseModel):
    items: list[PlazaAssistant]
    total: int


class AgentMessage(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    role: Literal['user', 'assistant']
    content: str = Field(min_length=1)

    @field_validator('content')
    @classmethod
    def text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('Nonempty text is required')
        return safe_text(value)


class AgentInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    messages: list[AgentMessage] = Field(min_length=1, max_length=96)

    @model_validator(mode='after')
    def history(self) -> 'AgentInput':
        if (
            self.messages[-1].role != 'user'
            or sum(len(item.content.encode('utf-8')) for item in self.messages) > MAX_HISTORY_BYTES
        ):
            raise ValueError('Last message must be user; history must fit 64KiB')
        return self


class PreviewRequest(AgentInput):
    client_request_id: UUID


class AgentStreamOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    include_progress: bool = Field(
        default=False, strict=True, description='开启 progress 事件，报告知识准备、生成和沙盒执行进度'
    )
    include_usage: bool = Field(
        default=False, strict=True, description='在成功结束前发送包含工具后续推理的合计 Token 用量'
    )


class AgentPublicRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=MAX_HISTORY_BYTES)
    conversation_id: UUID | None = None
    stream: bool = Field(default=False, strict=True)
    stream_options: AgentStreamOptions = Field(default_factory=AgentStreamOptions, description='仅用于流式响应')
    client_request_id: UUID | None = None

    @field_validator('user', 'message')
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip() or len(safe_text(value).encode('utf-8')) > MAX_HISTORY_BYTES:
            raise ValueError('Nonempty UTF-8 text within the input limit is required')
        return value
