"""Successful inference wire contracts shared by OpenAPI and protocol checks."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from daip.api.inference.schemas import ChatToolCall
from daip.runtime.contracts import RunError, RunStatus


class PromptTokensDetails(BaseModel):
    cached_tokens: int


class CompletionTokensDetails(BaseModel):
    reasoning_tokens: int


class TokenUsage(BaseModel):
    prompt_tokens_details: PromptTokensDetails | None = None
    completion_tokens_details: CompletionTokensDetails | None = None
    prompt_tokens: int | None = Field(description='已确认的输入 Token 数；供应商未提供时为 null')
    completion_tokens: int | None = Field(description='已确认的输出 Token 数；供应商未提供时为 null')
    total_tokens: int | None = Field(description='输入与输出合计；任一未确认时为 null')


class CompletionMessage(BaseModel):
    role: Literal['assistant']
    content: str | None = Field(description='模型回复正文。仅返回工具调用时可为空。')
    tool_calls: list[ChatToolCall] | None = Field(default=None, description='客户端要执行的函数调用。')
    reasoning_content: str | None = Field(default=None, description='供应商提供时返回的推理文本')


class CompletionChoice(BaseModel):
    index: int
    message: CompletionMessage
    logprobs: dict[str, object] | None = None
    finish_reason: str = Field(description='结束原因，例如 stop、length 或 tool_calls')


class _CompletionEnvelope(BaseModel):
    id: str = Field(description='平台运行对应的 chatcmpl 标识')
    object: Literal['chat.completion']
    created: int = Field(description='受理时间，Unix 秒')
    model: str = Field(description='平台模型 UUID')
    usage: TokenUsage = Field(description='供应商确认的 Token 用量；未知字段为 null')


class CompletionResponse(_CompletionEnvelope):
    choices: list[CompletionChoice] = Field(description='回复候选；包含序号、回复正文和结束原因')


class AgentReplyMessage(BaseModel):
    role: Literal['assistant']
    content: str = Field(description='助手整理工具结果后返回的回答正文。')
    reasoning_content: str | None = Field(default=None, description='供应商提供时返回的推理文本。')


class AgentReplyChoice(BaseModel):
    index: int
    message: AgentReplyMessage = Field(description='助手回复。工具由平台执行。')
    finish_reason: Literal['stop', 'length'] = Field(description='正常结束为 stop，达到输出上限为 length。')


class AgentOutputFile(BaseModel):
    file_id: UUID = Field(description='该回合生成的文件 ID，使用原密钥、user 和请求编号下载。')
    original_filename: str = Field(description='技能生成的文件名。')
    mime: str
    size: int


class AgentCompletionResponse(_CompletionEnvelope):
    choices: list[AgentReplyChoice] = Field(description='回答内容和结束原因。')
    conversation_id: UUID = Field(description='续聊时提交的会话标识')
    usage: TokenUsage = Field(description='本轮首次推理与工具调用后所有模型回复的合计用量。')
    skill_execution: Literal['completed', 'failed'] | None = Field(
        default=None, description='最近一次技能脚本执行状态，未调用时省略。'
    )
    output_files: list[AgentOutputFile] = Field(default_factory=list, description='本轮生成的成果文件，有文件时返回。')


class AgentPreparationRun(BaseModel):
    id: UUID
    status: RunStatus
    text: str = Field(description='回答正文')
    error: RunError | None


class AgentPreparationStatus(BaseModel):
    kind: Literal['knowledge_preparation']
    id: UUID
    status: str
    phase: str
    polling_url: str | None
    run: AgentPreparationRun | None
    error: RunError | None


class AgentPreparationResponse(AgentPreparationStatus):
    conversation_id: UUID


class AgentRequestStatus(BaseModel):
    client_request_id: UUID
    conversation_id: UUID
    status: str
    phase: Literal['knowledge_preparation', 'generation']
    run: AgentPreparationRun | None
    error: RunError | None
    usage: TokenUsage | None = Field(default=None, description='本轮首次推理与工具后续推理合计用量。')
    skill_execution: str | None = Field(
        default=None, description='最近一次脚本的状态，例如 waiting_sandbox、running、completed 或 failed。'
    )
    output_files: list[AgentOutputFile] = Field(default_factory=list, description='回答完成后可下载的成果文件。')


class EmbeddingItem(BaseModel):
    object: Literal['embedding']
    index: int = Field(description='对应输入文本的序号')
    embedding: list[float] | str = Field(description='该输入的浮点向量或 Base64 小端 Float32 数据。')


class EmbeddingResponse(BaseModel):
    object: Literal['list']
    model: str = Field(description='平台向量模型 UUID')
    data: list[EmbeddingItem] = Field(description='按输入序号返回的向量列表')
    usage: TokenUsage


class RerankDocument(BaseModel):
    text: str


class RerankItem(BaseModel):
    index: int = Field(description='原候选文档的序号')
    relevance_score: float = Field(description='相关性分数')
    document: RerankDocument | None = Field(default=None, description='return_documents=true 时返回')


class RerankBilledUnits(BaseModel):
    search_units: int | None = None


class RerankTokens(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None


class RerankMeta(BaseModel):
    billed_units: RerankBilledUnits
    tokens: RerankTokens


class RerankResponse(BaseModel):
    id: str = Field(description='平台运行 UUID')
    model: str = Field(description='平台重排模型 UUID')
    results: list[RerankItem] = Field(description='按相关性排序的候选结果')
    meta: RerankMeta = Field(description='供应商确认的检索单元与 Token 用量')
