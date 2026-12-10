"""Existing inference wire DTOs; model execution stays in application."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from daip.modules.models.public import AgentModelMessage, ChatContentPart, ChatImagePart, ModelToolCall
from daip.shared.numbers import MAX_SAFE_INTEGER

MAX_STOPS = 4
MAX_ITEMS = 256
MAX_ITEM_BYTES = 32768
MAX_QUERY_BYTES = 8192
MAX_CONTENT_PARTS = 32
ReasoningEffort = Literal['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']


class PublicBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model: UUID
    user: str | None = Field(default=None, max_length=256)


class ChatFunctionArguments(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z_][A-Za-z0-9_-]*$')
    arguments: str = Field(max_length=100000)


class ChatToolCall(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1, max_length=200)
    type: Literal['function']
    function: ChatFunctionArguments


class Message(BaseModel):
    model_config = ConfigDict(extra='forbid')
    role: Literal['system', 'developer', 'user', 'assistant', 'tool']
    content: str | list[ChatContentPart] | None = Field(default=None, max_length=64000)
    tool_calls: list[ChatToolCall] = Field(default_factory=list, max_length=20)
    tool_call_id: str | None = Field(default=None, min_length=1, max_length=200)
    reasoning_content: str | None = Field(default=None, max_length=200000)
    name: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{1,64}$')

    @model_validator(mode='after')
    def validate_message(self) -> 'Message':
        if isinstance(self.content, list):
            if not 1 <= len(self.content) <= MAX_CONTENT_PARTS:
                raise ValueError('Invalid content part count')
            if self.role != 'user' and any(isinstance(part, ChatImagePart) for part in self.content):
                raise ValueError('Image input requires a user message')
        if not self.content and not ((self.role in {'assistant', 'tool'} and self.content == '') or self.tool_calls):
            raise ValueError('Message content is required')
        if bool(self.tool_call_id) != (self.role == 'tool') or any(c < ' ' for c in self.tool_call_id or ''):
            raise ValueError('Tool results require a valid tool_call_id')
        if self.tool_calls and self.role != 'assistant':
            raise ValueError('Only assistant messages can contain tool calls')
        if self.reasoning_content and self.role != 'assistant':
            raise ValueError('Only assistant messages can contain reasoning_content')
        self.agent_message()
        return self

    def agent_message(self) -> AgentModelMessage:
        parts = tuple(self.content) if isinstance(self.content, list) else ()
        return AgentModelMessage(
            role=self.role,
            content=self.content
            if isinstance(self.content, str)
            else ''.join(part.text for part in parts if part.type == 'text'),
            content_parts=parts,
            name=self.name,
            tool_calls=tuple(
                ModelToolCall(id=call.id, name=call.function.name, arguments=call.function.arguments)
                for call in self.tool_calls
            ),
            tool_call_id=self.tool_call_id,
            reasoning_content=self.reasoning_content or '',
        )


class ChatFunction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z_][A-Za-z0-9_-]*$')
    description: str | None = Field(default=None, max_length=16000)
    parameters: dict[str, object] | None = None
    strict: bool | None = Field(default=None, strict=True)


class ChatTool(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['function']
    function: ChatFunction


class ChatNamedFunction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z_][A-Za-z0-9_-]*$')


class ChatNamedToolChoice(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['function']
    function: ChatNamedFunction


class ChatTextFormat(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['text', 'json_object']


class JSONSchemaDefinition(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(pattern=r'^[A-Za-z0-9_-]{1,64}$')
    description: str | None = Field(default=None, max_length=16000)
    schema_: dict[str, object] = Field(alias='schema')
    strict: bool | None = None


class ChatJSONSchemaFormat(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['json_schema']
    json_schema: JSONSchemaDefinition


ChatResponseFormat = Annotated[ChatTextFormat | ChatJSONSchemaFormat, Field(discriminator='type')]
ClientMetadata = Annotated[
    dict[Annotated[str, Field(max_length=64)], Annotated[str, Field(max_length=512)]],
    Field(max_length=16),
]


class ChatStreamOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    include_usage: bool = Field(default=False, strict=True, description='流式结束前返回一条独立用量帧。')
    include_obfuscation: bool | None = Field(default=None, strict=True)


class ChatThinking(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['enabled', 'disabled', 'auto', 'adaptive']


class ChatReasoning(BaseModel):
    model_config = ConfigDict(extra='forbid')
    effort: ReasoningEffort | None = None
    enabled: bool | None = Field(default=None, strict=True)


class ChatBody(PublicBody):
    messages: list[Message] = Field(min_length=1, max_length=100)
    stream: bool = Field(default=False, strict=True)
    store: Literal[False] | None = Field(
        default=False,
        description='兼容 OpenAI 请求。支持 false 或 null，沿用 DAIP 自身的运行记录保留策略。',
    )
    n: Annotated[int, Field(strict=True, ge=1, le=1)] | None = None
    metadata: ClientMetadata | None = None
    service_tier: Literal['auto', 'default', 'flex', 'priority', 'scale'] | None = None
    seed: int | None = Field(default=None, strict=True, ge=-MAX_SAFE_INTEGER, le=MAX_SAFE_INTEGER)
    logprobs: bool | None = Field(default=None, strict=True)
    top_logprobs: int | None = Field(default=None, strict=True, ge=0, le=20)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    max_tokens: int | None = Field(default=None, strict=True, gt=0, le=MAX_SAFE_INTEGER)
    max_completion_tokens: int | None = Field(
        default=None,
        strict=True,
        gt=0,
        le=MAX_SAFE_INTEGER,
        description='最大输出 Token 数，可替代 max_tokens。两项同时提供时数值须相同，实际值以模型配置为上限。',
    )
    stream_options: ChatStreamOptions | None = Field(default=None, description='仅用于 stream=true 的响应。')
    reasoning_effort: ReasoningEffort | None = Field(default=None, description='由模型连接支持的推理强度。')
    thinking: ChatThinking | None = None
    enable_thinking: bool | None = Field(default=None, strict=True)
    reasoning: ChatReasoning | None = None
    thinking_budget: int | None = Field(default=None, strict=True, gt=0, le=MAX_SAFE_INTEGER)
    response_format: ChatResponseFormat | None = None
    tools: list[ChatTool] = Field(default_factory=list, max_length=128)
    tool_choice: Literal['auto', 'none', 'required'] | ChatNamedToolChoice | None = None
    parallel_tool_calls: bool | None = Field(default=None, strict=True)
    presence_penalty: float | None = Field(default=None, ge=-2, le=2)
    frequency_penalty: float | None = Field(default=None, ge=-2, le=2)
    stop: str | list[str] | None = None

    def reasoning_options(self) -> tuple[ReasoningEffort | None, bool | None]:
        nested_effort = self.reasoning.effort if self.reasoning else None
        if self.reasoning_effort is not None and nested_effort is not None and self.reasoning_effort != nested_effort:
            raise ValueError('Conflicting reasoning effort settings')
        effort = self.reasoning_effort or nested_effort
        enabled = {
            value
            for value in (
                self.enable_thinking,
                self.reasoning.enabled if self.reasoning else None,
                {'enabled': True, 'disabled': False}.get(self.thinking.type) if self.thinking else None,
                effort != 'none' if effort else None,
            )
            if value is not None
        }
        if len(enabled) > 1:
            raise ValueError('Conflicting thinking settings')
        return effort, next(iter(enabled), None)

    @model_validator(mode='after')
    def validate_chat_options(self) -> 'ChatBody':
        if self.max_tokens is not None and self.max_completion_tokens not in {None, self.max_tokens}:
            raise ValueError('Conflicting token limits')
        if self.stream_options is not None and not self.stream:
            raise ValueError('stream_options requires streaming')
        if self.top_logprobs is not None and self.logprobs is not True:
            raise ValueError('top_logprobs requires logprobs=true')
        _, enabled = self.reasoning_options()
        if self.thinking_budget is not None and enabled is False:
            raise ValueError('thinking_budget requires thinking to be enabled')
        names = {tool.function.name for tool in self.tools}
        if len(names) != len(self.tools):
            raise ValueError('Tool names must be unique')
        if isinstance(self.tool_choice, ChatNamedToolChoice) and self.tool_choice.function.name not in names:
            raise ValueError('tool_choice must reference a declared function')
        if self.tool_choice == 'required' and not names:
            raise ValueError('tool_choice required needs tools')
        return self

    @field_validator('store', mode='before')
    @classmethod
    def validate_store(cls, value: object) -> Literal[False] | None:
        if value is not False and value is not None:
            raise ValueError('Only store=false or null is supported')
        return value

    @field_validator('stop')
    @classmethod
    def validate_stop(cls, value: str | list[str] | None) -> str | list[str] | None:
        if isinstance(value, list) and (
            not 1 <= len(value) <= MAX_STOPS or any(not item or len(item) > MAX_ITEMS for item in value)
        ):
            raise ValueError('Invalid stop sequences')
        if isinstance(value, str) and (not value or len(value) > MAX_ITEMS):
            raise ValueError('Invalid stop sequence')
        return value


class AgentRequestCancel(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user: str = Field(min_length=1, max_length=128, description='发起此回合时提交的终端用户标识')


EmbeddingToken = Annotated[int, Field(strict=True, ge=0, le=MAX_SAFE_INTEGER)]
EmbeddingTokenInput = Annotated[list[EmbeddingToken], Field(min_length=1, max_length=MAX_ITEM_BYTES)]


class EmbeddingBody(PublicBody):
    input: str | list[str] | EmbeddingTokenInput | list[EmbeddingTokenInput] = Field(
        description='文本、文本数组、Token ID 数组或批量 Token ID 数组。'
    )
    encoding_format: Literal['float', 'base64'] = Field(
        default='float', description='返回浮点数组或 Base64 编码的小端 Float32 向量。'
    )
    dimensions: int | None = Field(default=None, strict=True, ge=1, le=65536)

    @field_validator('input')
    @classmethod
    def validate_input(
        cls, value: str | list[str] | list[int] | list[list[int]]
    ) -> str | list[str] | list[int] | list[list[int]]:
        if isinstance(value, str):
            if not value or len(value.encode()) > MAX_ITEM_BYTES:
                raise ValueError('Invalid embedding input')
        elif not value or (not isinstance(value[0], int) and len(value) > MAX_ITEMS):
            raise ValueError('Invalid embedding input count')
        elif any(isinstance(item, str) and (not item or len(item.encode()) > MAX_ITEM_BYTES) for item in value):
            raise ValueError('Invalid embedding input')
        return value

    def embedding_inputs(self) -> tuple[tuple[str, ...], tuple[tuple[int, ...], ...]]:
        if isinstance(self.input, str):
            return (self.input,), ()
        if all(isinstance(item, str) for item in self.input):
            return tuple(item for item in self.input if isinstance(item, str)), ()
        if all(isinstance(item, int) for item in self.input):
            return (), (tuple(item for item in self.input if isinstance(item, int)),)
        return (), tuple(tuple(item) for item in self.input if isinstance(item, list))


class Document(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str


class RerankBody(PublicBody):
    query: str = Field(min_length=1)
    documents: list[str | Document] = Field(min_length=1, max_length=256)
    top_n: int | None = Field(default=None, strict=True, ge=1)
    return_documents: bool = Field(default=False, strict=True)

    @model_validator(mode='after')
    def validate_documents(self) -> 'RerankBody':
        if len(self.query.encode()) > MAX_QUERY_BYTES or (self.top_n is not None and self.top_n > len(self.documents)):
            raise ValueError('Invalid rerank input')
        if any(
            not (text := doc if isinstance(doc, str) else doc.text) or len(text.encode()) > MAX_ITEM_BYTES
            for doc in self.documents
        ):
            raise ValueError('Invalid rerank documents')
        return self
