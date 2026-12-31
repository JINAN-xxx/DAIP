# 模型 API 接入

在「开发接入」创建应用和访问密钥，勾选「模型调用」并授权目标模型。使用同一把 Bearer Key 请求 `GET /v1/models`，将返回的 `data[].id` 中的平台模型 UUID 填到 `model`。 [访问密钥](developer-keys.md)

兼容客户端的 Base URL 填 `<DAIP 访问地址>/v1`。在 ZCode 或 DeepSeek Harness 中按所需的客户端协议选择 Chat Completions 或 Responses。文件、知识库等资源操作使用独立的 `/api/v1`。 [资源 API](resources-v1.md)

| API 格式 | 路径 | 输入 | 流式结束标志 |
| --- | --- | --- | --- |
| Chat Completions | `POST /v1/chat/completions` | `messages` | `data: [DONE]` |
| Responses | `POST /v1/responses` | `input` | `response.completed`，达到输出上限时为 `response.incomplete` |

## 模型查询、向量和重排

- 已知模型 ID 时，可用 `GET /v1/models/{model_id}` 查询该密钥授权且当前可调用的模型。
- `POST /v1/embeddings` 接受文本、文本数组、Token ID 数组或批量 Token ID 数组。`encoding_format` 支持 `float` 和 `base64`，后者返回小端 Float32 向量。OpenAI Python SDK 默认请求 Base64，并自动解码为浮点数组。Token ID 使用上游模型的分词器。
- `POST /v1/rerank` 按相关性分数降序输出，最多返回 `top_n` 条。同分时按原候选序号排序。

## 调用示例

将 `DAIP_BASE_URL`、`DAIP_API_KEY` 和 `DAIP_MODEL_ID` 写入调用环境。以下示例使用 OpenAI Python SDK。

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url=os.environ["DAIP_BASE_URL"],
    api_key=os.environ["DAIP_API_KEY"],
)
model = os.environ["DAIP_MODEL_ID"]

for chunk in client.chat.completions.create(
    model=model,
    messages=[{"role": "user", "content": "你好"}],
    stream=True,
    store=False,
):
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="", flush=True)
print()

response = client.responses.create(model=model, input="你好", store=False)
print(response.output_text)
```

Chat Completions 流式正文在 `choices[].delta.content`，推理文本可读取 `choices[].delta.reasoning_content`。开启 `stream_options.include_usage` 时，结束前收到一条 `choices: []` 的用量帧。Responses 流式正文使用 `response.output_text.delta` 事件，完整结果和用量从结束事件的 `response` 读取。流开始后也应检查错误帧或 `response.failed` 事件。

## 多轮与工具调用

Chat Completions 在 `messages` 中携带历史，`tools` 使用嵌套的 `function` 定义，可用 `tool_choice` 指定选择规则。客户端收到 `tool_calls` 后执行函数，将助手的工具调用消息和包含原 `tool_call_id` 的 `role: "tool"` 消息一起传回。流式客户端按 `tool_calls[].index` 合并各段函数参数。

Responses 在 `input` 中携带历史，`tools` 使用扁平函数定义。将返回的 `function_call` 项和结果一起带入下一轮。结果项格式如下。

```json
{
  "type": "function_call_output",
  "call_id": "call_example",
  "output": "{\"status\": \"ok\"}"
}
```

Responses 当前采用客户端管理历史的方式。使用 `store: false` 和 `background: false` 或省略这两项。续聊时省略 `previous_response_id`。DAIP 的运行记录继续按平台策略管理。

## 输出格式与模型能力

- **结构化输出**通过 Chat Completions 的 `response_format` 或 Responses 的 `text.format` 指定。取 `json_object` 时请求 JSON 对象，取 `json_schema` 时须提供名字和 Schema，并选择支持该格式的上游模型。Chat Completions 将定义放在 `response_format.json_schema`，Responses 将定义放在 `text.format` 里。
- **媒体输入**使用 Chat Completions 消息中的 `image_url`、`input_audio`、`audio_url`、`video_url` 或 `file`。Responses 支持 `input_image` 与 `input_file`，也可接收 Chat Completions 的媒体内容块。远程媒体 URL 使用 HTTPS。图片输入取决于 DAIP 的模型视觉配置，音频、视频、文件和结构化输出取决于上游模型能力。两个对话接口的请求体上限均为 8 MiB。
- **生成参数**中的 `temperature` 可省略。Chat Completions 的 `max_completion_tokens`、`max_tokens` 和 Responses 的 `max_output_tokens` 都表示本轮输出上限，实际值受模型配置约束。Chat Completions 支持单候选 `n: 1`、`store: false`、`metadata` 和流式混淆开关。`seed`、`logprobs`、`top_logprobs`、显式服务层级和推理预算取决于上游支持。
- **用量**来自上游返回。缓存与推理 Token 明细可随响应返回，平台按已确认的实际用量结算。 [计量规则](model-provider-usage.md)

## 浏览器跨域调用

在部署配置中把浏览器页面的来源加入 `CORE_ALLOWED_ORIGINS`。MCP 调用可发送 `MCP-Protocol-Version`。助手异步调用可发送 `Prefer: respond-async`，浏览器可读取响应的 `Preference-Applied` 和 `Location`。[助手异步调用](assistant-conversations.md)

## 排查客户端错误

| 表现 | 检查项 |
| --- | --- |
| `404 not_found` | 核对 Base URL 是否以 `/v1` 结尾，以及客户端是否选中了对应的 API 格式。 |
| `400 invalid_request` | 查看响应的 `error.param`，核对字段名、类型和模型能力。 |
| `provider_invalid_request` | 上游模型拒绝了请求参数。核对所选模型的能力并调整请求。非流式返回 HTTP 400，已开始的流式请求在流内报告错误。 |
| `401`、`403` | 核对 Bearer Key、模型调用权限及目标模型授权。 |
| `413 request_too_large` | 检查完整 JSON 请求的字节数，包括 Base64 数据。 |
| `429 rate_limit_exceeded` | 检查平台请求频率、并发与预算。有 `Retry-After` 时按提示等待。 |
| `429 provider_rate_limited` | 模型服务商限制请求。优先按消息中的时间窗口和计量项调整调用频率。若未说明原因且持续出现，请联系管理员检查服务商限额。 |
| `502 provider_insufficient_balance` | 服务商账号欠费或余额不足。请联系管理员处理服务商账单或更换已授权的模型。 |
| `502 provider_quota_exhausted` | 服务商额度已用尽。请先补充额度、等待配额恢复或切换模型。增加 DAIP 积分无法恢复服务商额度。 |

已建立的流式响应仍为 HTTP 200。Chat Completions 检查流末尾的 `error.code` 和 `error.message`，Responses 检查 `response.failed` 事件中的 `response.error`。

运行实例的「开发接入 → API 说明 → 推理 API → 模型调用」及 `/api/developer/docs/inference` 提供实际字段定义和 curl 示例。
