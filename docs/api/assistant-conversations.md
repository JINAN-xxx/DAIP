# 私人智能助手与正式对话

私人助手由迁移 `0040_assistant_agents` 引入，开发者密钥对象授权由 `0044_key_object_grants` 引入。助手维护最新配置与启用状态，保存后用于下一次调用。正式会话与外部 API 要求启用。

## 配置与操作

配置包括模型、提示词、欢迎语、温度、输出长度、技能和知识库。输出长度必须符合模型配置。启用和停用使用 POST /api/agents/{agent_id}/enable 与 /disable，请求携带当前 expected_version，防止并发覆盖；它不是可选择的历史发布版本。

私人使用无需绑定开发者应用。通过外部 API 调用时，助手须绑定密钥所属的启用应用。打开助手的「API → 创建密钥」可快捷签发仅允许调用此助手的密钥。若还需调用其他助手、直接调用模型或使用资源 API，请在「开发接入 → 访问密钥」中组合授权。

对象授权密钥须含 `agents:invoke` 和当前助手的 `agent_id`。助手内部使用模型和检索依赖所产生的用量计入调用密钥及其所属账户。自动摘要与当前回合共享一个密钥并发名额，各自记录用量。升级至对象授权后，外部客户端须使用重新签发的开发者访问密钥。参见[访问密钥管理](developer-keys.md)。

使用 `POST /v1/agents/{agent_id}/chat/completions` 发起外部调用。请求包含 `user`、本轮 `message` 和 `client_request_id`。也可用 `Idempotency-Key` 请求头传入 UUID。首轮省略 `conversation_id`，续聊带上服务端返回的 ID，并沿用相同的 `user`。调用方的服务端负责验证终端用户，并传入稳定的用户标识。新回合使用新的 UUID，同一回合重试沿用原请求体和原密钥。

普通请求在同一次连接上返回完整 JSON 或流式 SSE，两者均包含 `conversation_id`。知识准备等待超过 30 秒时，若尚未开始响应则返回 HTTP 504，已开始的进度流通过 SSE 发送超时错误。重试时沿用原密钥、请求体和 UUID。需要异步观察知识准备时，发送 `Prefer: respond-async`，按 202 回执的 `polling_url` 使用原密钥轮询。公开响应提供进度、错误和主运行。主运行包含 `id`、`status`、`text` 和 `error`，`run.status` 为 `completed` 时可从 `run.text` 取得完整回答。若要取标准 JSON 或 SSE 响应，移除 `Prefer: respond-async` 并重发原请求。

### 断线后取回原回合

1. 使用原密钥和相同的 `user` 请求 `GET /v1/agents/{agent_id}/requests/{client_request_id}?user=...`。知识准备期间断线，已接纳的准备可继续。生成期间断线时，服务端会检查当前回合是否已登记成果文件。已有文件时原回合继续执行，否则平台请求取消在途生成。
2. 若状态为 `running`，请等待原回合结束。`skill_execution=completed` 只表示最近一个脚本执行成功。主运行 `run.status=completed` 后，从 `output_files` 取出文件编号，按下方下载示例获取原件。JSON 和 SSE 客户端也可使用原密钥、原请求体和同一个 UUID 重发请求。重试复用原回合，不重复执行脚本或扣费。后台继续执行产生的模型调用仍按实际用量计费。
3. 如需停止，请显式调用当前回合的 `/cancel` 接口。即使已有成果，也会请求取消在途运行。已取消的回合重试时，普通请求返回 HTTP 409，已开启的 SSE 返回流内错误 `agent_request_cancelled`。失败或取消后，请核实业务结果，再决定是否用新 UUID 发起新回合。

已受理的 Run 保存实际输入、模型绑定、技能修订、来源和费用事实。更新配置不能改写正在执行的请求。知识准备期间依赖变化会要求重新发送。停用后不接纳新正式调用，排队调用在执行前复核启用状态与权限。

## 通过对话使用时间和技能脚本

业务系统发送自然语言问题。助手根据问题和技能说明决定是否调用工具，执行与结果回传都由平台完成。请求体沿用 `user`、`message`、回合 UUID 和可选的 `conversation_id`，调用方无需提交脚本路径、工具定义、参数或工具结果。

- `get_current_time` 读取系统时钟，返回带 `+08:00` 的时间和 `Asia/Shanghai`。例如发送“现在是北京时间几点？”即可。每轮最多查询一次，查询本身无需技能和沙盒。
- `run_skill_script` 需要支持工具调用的模型、可用的助手沙盒，以及应用所属账号的「技能 → 使用」和「智能助手 → 执行技能脚本」权限。仅能运行本轮助手已绑定并通过校验的技能版本中的 Python、Shell 和 Node.js 脚本，每轮最多调用 4 次。缺少脚本执行权限时，助手仍可使用有权读取的技能说明。
- 密钥需要 `agents:invoke` 和当前助手的对象授权。脚本调用使用助手的沙盒名额。生成回答的各次模型调用归入原应用、原密钥及所属账号，共用本轮的一个并发名额和一次请求额度。平台按各次模型实际用量结算，Token、积分和金额限制按配置生效。

### 调用与返回示例

以下示例假定助手已绑定能生成报告的技能。将 `ORIGIN` 设为部署地址，`AGENT_ID` 设为助手 ID，并在接入方服务端设置 `API_KEY`。每轮生成一个新的 `REQUEST_ID`，重试沿用原值。

```bash
END_USER=customer-123
REQUEST_ID=$(python3 -c 'import uuid; print(uuid.uuid4())')
curl --fail-with-body "$ORIGIN/v1/agents/$AGENT_ID/chat/completions" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Idempotency-Key: $REQUEST_ID" \
  -H 'Content-Type: application/json' \
  --data '{"user":"customer-123","message":"请查询当前北京时间，按已绑定的报告技能生成文件。","stream":false}'
```

```json
{
  "id": "chatcmpl-11111111111141118111111111111111",
  "object": "chat.completion",
  "created": 1797501600,
  "model": "00000000-0000-4000-8000-000000000001",
  "conversation_id": "00000000-0000-4000-8000-000000000003",
  "choices": [{"index": 0, "message": {"role": "assistant", "content": "已按北京时间生成报告。"}, "finish_reason": "stop"}],
  "skill_execution": "completed",
  "output_files": [{"file_id": "00000000-0000-4000-8000-000000000002", "original_filename": "report.txt", "mime": "text/plain", "size": 9}],
  "usage": {"prompt_tokens": 51, "completion_tokens": 9, "total_tokens": 60}
}
```

读取 `choices[0].message.content` 获取最终回答。调用脚本时，`skill_execution` 表示最近一次脚本的状态。生成并登记文件时，`output_files` 列出文件编号、原始文件名、MIME 类型和字节数。仅查询时间时读取回答正文即可。回合查询的回答正文位于 `run.text`，顶层提供 `usage`、`skill_execution` 和 `output_files`。异步知识准备回执只提供精简运行信息，获取文件时请查询原回合。

用同一把密钥和该回合的 `user`、`REQUEST_ID` 下载文件。将 `FILE_ID` 设为响应中的 `output_files[].file_id`。

```bash
curl --fail-with-body --get "$ORIGIN/v1/agents/$AGENT_ID/requests/$REQUEST_ID/files/$FILE_ID/download" \
  -H "Authorization: Bearer $API_KEY" \
  --data-urlencode "user=$END_USER" --output report.txt
```

下载成功返回二进制内容，单段 Range 请求成功返回 206，范围无效返回 416。原回合、密钥、用户或文件归属不匹配，或会话已删除时，文件不可下载。

### 未获脚本执行权限的返回示例

应用所属账号有权调用助手和使用技能，但缺少「执行技能脚本」时，助手仍能依据技能说明回答。请求可能返回 HTTP 200。以下是一次只返回文字的 JSON 响应节选。

~~~json
{
  "choices": [{"index": 0, "message": {"role": "assistant", "content": "可以提供报表填写说明。"}, "finish_reason": "stop"}],
  "usage": {"prompt_tokens": 17, "completion_tokens": 3, "total_tokens": 20}
}
~~~

本轮未调用脚本时，JSON 和 SSE 结束帧均省略 `skill_execution` 和 `output_files`。有执行权限但模型未调用脚本时也会出现相同结果。需要交付文件时，请核对 `output_files` 中是否包含目标文件，再下载并验证内容。缺少助手调用权限时，按 403 或 404 处理。

### 异常处理

| 返回 | 建议处理 |
| --- | --- |
| 200 且 `skill_execution=failed` | 助手已回复，最近一次脚本执行失败。读取回答中的原因，核对技能包、输入和沙盒可用性。 |
| 400 / 422 | 检查请求格式、稳定 UUID 和模型上下文。客户端传入 `tools`、`tool_choice` 等额外参数会被拒绝。 |
| 401 / 403 / 404 | 核对密钥有效性、账号权限、应用绑定、助手启用状态、技能可用性和用户归属。 |
| 409 | 核对同一请求的内容是否一致，以及会话中是否有进行中的回合。 |
| 429 | `provider_rate_limited` 表示服务商限制请求。`rate_limit_exceeded` 表示平台限额。先查询原回合，有 Retry-After 时按提示等待。 |
| 502 且错误码为 `provider_insufficient_balance` 或 `provider_quota_exhausted` | 上游账号欠费、余额不足或配额耗尽。先检查原回合和工具结果，联系管理员恢复上游额度后再调用。 |
| 502 / 503 / 504 或流中返回 `error` | 第一步查询原回合状态。确认已失败或取消，再使用新编号。脚本可能已经执行，请先核对业务结果。 |

## 回合查询与停止

| 方法 | 路径 | Key 能力 |
| --- | --- | --- |
| GET | /v1/agents/{agent_id}/requests/{client_request_id} | `agents:invoke` |
| POST | /v1/agents/{agent_id}/requests/{client_request_id}/cancel | `agents:invoke` |

路径里的 UUID 取自调用时的 `client_request_id` 或 `Idempotency-Key`。两个接口都要求原密钥和相同的 `user`。查询将 `user` 放入 URL 查询参数，停止将 `user` 放入 JSON 请求体。

查询返回 `conversation_id`、`phase`（`knowledge_preparation` 或 `generation`）、`status`、`run` 和 `error`。进入生成阶段后会返回 `run`，完成后可从 `run.text` 读取回答。准备阶段的 `run` 为 `null`。回合尚未受理、会话已删除或密钥与用户不匹配时返回 404。

停止请求返回当前状态。生成阶段的 `cancel_requested` 表示正在停止，可继续查询直到 `cancelled`。如果回答先完成，停止会返回 `completed`，可用查询接口读取正文。重复停止沿用原回合的当前状态。

## 流式进度与用量

发送 `stream: true` 时可传入 `stream_options`。两个选项的默认值均为 `false`。

```json
{
  "user": "customer-123",
  "message": "这份资料的主要结论是什么？",
  "client_request_id": "b8e41509-95b9-4504-a23d-df406fa8d639",
  "stream": true,
  "stream_options": {"include_progress": true, "include_usage": true}
}
```

- `include_progress: true` 通过 SSE 的 `event: progress` 发送知识准备和生成状态。事件的 JSON 包含 `phase`、`status`，知识准备事件另含 `step`。生成阶段可能附带 `skill_execution`，表示等待沙盒（`waiting_sandbox`）、执行中（`running`）、完成（`completed`）或失败（`failed`）。快速步骤可能合并。流式正文从 `choices[0].delta.content` 拼接，脚本状态和成果文件在有 `finish_reason` 的结束帧顶层读取。需要知识准备时会提前开始 SSE，准备等待超时通过流内错误 `knowledge_preparation_wait_timeout` 发送。显式传入 `Prefer: respond-async` 时，知识准备仍优先返回 202。
- `include_usage: true` 在成功结束的 `[DONE]` 之前发送 `choices: []` 的独立用量帧。`usage` 含 `prompt_tokens`、`completion_tokens` 和 `total_tokens`。用量合计首次推理和工具调用后的各次推理，检索及摘要单独记账。供应商未确认的字段为 `null`。客户端读取正文时可按 `choices` 是否为空区分。

## 会话与记忆

会话按用户、助手和会话隔离。管理员不自动获得其他用户的私人会话。欢迎语仅展示，不发送给模型，不产生推理费用。

网页正式会话和外部 API 会话共用持续 checkpoint 与自动摘要，保存完整业务问答。系统按模型输入容量整理较早历史并保留近期原文，摘要和主回答各自记录模型用量。API 会话按应用、助手和 `user` 隔离。配置调试按页面提交的消息运行，不写入正式会话。

知识检索使用已有持久准备链，检索原文只作为本轮参考资料，不累积进用户问题。历史回答与摘要涉及的知识来源也会复核权限；资料被撤权或移出配置后，请新建会话。助手按本次请求受理时的技能版本读取指令。

网页正式会话（含广场）、配置调试和外部 API 都可按需查询北京时间或执行已授权的技能脚本。脚本执行需要可用的沙盒、支持工具调用的模型和「智能助手 → 执行技能脚本」权限（`platform:agents:execute_skill`）。每轮最多调用 4 次脚本，失败的尝试也计入次数。外部 API 按应用所属账号核对权限，详见[工具调用与文件下载](#通过对话使用时间和技能脚本)。

网页端在刷新、断线或关闭页面后可继续观察原 Run。相同请求标识返回原结果，内容变化返回冲突。同一会话只接受一个在途主回复。

## 在控制台调试草稿

保存助手后即可在「配置调试」验证已绑定的技能，无需先启用或申请上架。调试使用登录账号的权限。模型按需调用脚本，调试请求中无需填写脚本路径。没有「执行技能脚本」权限时，只使用获准读取的技能说明。

- 控制台通过 `POST /api/agents/{agent_id}/preview` 提交 `messages` 和 `client_request_id`，按运行编号查看结果。需要检索时先等待知识准备完成。
- `result.skill_execution` 表示最新阶段。`result.skill_results` 按调用顺序记录技能、脚本、状态和文本输出。失败时查看 `code`、`error` 和可选的 `stderr`。模型能正常回复时，脚本仍可能失败。调试明细不加入外部 API 响应。
- `result.output_files` 中的文件可通过 `GET /api/agents/{agent_id}/preview/{run_id}/files/{file_id}/download` 下载，默认 24 小时后过期。该接口要求本人登录且仍具备调试、技能使用和执行脚本权限。

## API 会话管理

| 方法 | 路径 | Key 能力 |
| --- | --- | --- |
| GET | /v1/agents/{agent_id}/conversations | `agents:invoke` 和 `agents:history_read` |
| GET | /v1/agents/{agent_id}/conversations/{conversation_id} | `agents:invoke` 和 `agents:history_read` |
| DELETE | /v1/agents/{agent_id}/conversations/{conversation_id} | `agents:invoke` 和 `agents:history_delete` |

三个接口都要求查询参数 `user`，取值与对话请求相同。复制 curl 示例时，将 `END_USER` 设为该值。删除示例还需要详情返回的 `EXPECTED_VERSION`。列表最多返回 50 个会话，使用最后一项的 ID 作为下一页的 `before`。详情最多返回 50 个回合，按时间正序返回问答和状态，使用 `next_before` 继续读取更早回合。删除使用详情中的 `version` 作为查询参数 `expected_version`。存在进行中的知识准备或回答时返回 409。删除后查询和续聊返回 404，后台仍按现有策略保留账务和审计记录。

签发时在「开发接入 → 访问密钥」显式选择所需的会话能力和智能体。历史能力只覆盖当前应用中该密钥获准访问的智能体及请求指定的 `user`。接入方服务端应校验终端用户身份，并为同一用户传入稳定标识。

## 网页接口

| 方法 | 路径 | 行为 |
| --- | --- | --- |
| GET | /api/agents/{agent_id}/conversations | 本人的会话列表，支持 before 游标 |
| POST | /api/agents/{agent_id}/conversations | 使用 client_request_id 幂等创建 |
| GET | /api/agents/{agent_id}/conversations/{conversation_id} | 会话及问答，支持更早消息游标 |
| PATCH | /api/agents/{agent_id}/conversations/{conversation_id} | 使用 title 和 expected_version 重命名 |
| DELETE | /api/agents/{agent_id}/conversations/{conversation_id} | 使用 expected_version 删除，成功返回 204 |
| POST | /api/agents/{agent_id}/conversations/{conversation_id}/runs | 提交 message 和 client_request_id，返回 Run 或知识准备信息 |
| GET | /api/agents/{agent_id}/conversations/submissions/{request_id} | 按 `create_id`、可选 `conversation_id` 和 `plaza` 查询本人请求的受理状态 |

运行查询、SSE 与停止继续使用 /api/runs。会话 DTO 的 version 用于并发修改校验；memory_available 表示能否继续新版记忆，summary_used 表示已接受记忆是否使用过摘要。回合保存助手名称与对应 Run，不再携带发布版本。

浏览器只保存待确认提交的标识，消息和附件信息只在当前页面内存中保留。刷新后按原标识查询受理状态。若已受理则打开原会话。若暂未查到，则由用户重新输入和选择附件，发送仍使用原请求 ID，避免与迟到的原请求重复受理。查询只返回 `conversation_id` 和 `accepted`，限定当前账号、助手和会话场景。

## 删除与升级

删除要求当前会话没有正在检索、排队或生成的主回复。已删除会话从列表、详情和对应内容读取入口隐藏；原创建请求不能恢复它。后台独立回收 SDK 状态，原 Run、审计与账务保留。

升级保留旧问答和精确调用快照。旧会话只读，新建会话使用自动记忆；不自动导入或清空历史。迁移前完成或明确取消活跃助手/Work 运行与知识准备，备份数据库，再统一升级 API 与 Worker。

执行、摘要计费和存储边界见[智能助手执行与记忆](../architecture/assistant-langchain.md)。

## 助手广场

1. **提交申请。** 具有「智能助手 → 申请上架」（`platform:agents:plaza_publish`）权限的所有者可在「我的助手」为已启用的助手选择「申请上架」或「申请更新」，填写申请理由和建议可见范围。保存配置不会直接更新广场。
2. **审批生效。** 具有「上架审批」（`platform:agents:plaza_review`）权限的审批人核对送审配置。批准时确定最终可见范围，可选全员或一个有效部门。驳回时须填写原因。申请获批后广场才使用该配置。
3. **撤回或下架。** 具有助手查看权限的所有者可撤回本人的待审批申请，或下架本人已上架的助手。超级管理员可紧急下架。下架按上架版本校验，成功返回 204。停用助手会暂停访问，重新启用后可继续使用仍在架的版本。

绑定的知识库须由申请人拥有，已迁移到库级资料权限，且申请人仍有检索权限。提交申请时须明确允许通过此助手检索资料（`allow_knowledge`）。首次申请时，「允许展示来源」（`allow_source_display`）默认关闭。申请更新时，页面沿用当前上架版本的选择。启用后，可见范围内的使用者可查看命中的文档名和引用片段。查看完整原文、下载文件仍需使用者本人取得相应授权。

下架或更新版本移除资料后，旧会话不会继续将已撤回的资料用于新回答。API 应用可以保留绑定，外部调用按现有 Key 授权。广场助手可绑定平台技能或发布者的个人技能。每次受理按发布者解析技能并保留执行快照。使用者可通过该助手使用绑定的个人技能，技能目录、详情和文件下载继续检查所有权。

广场详情只返回公开展示信息。在获批可见范围内且有助手使用权限的用户可通过广场建立自己的会话，历史和用量按调用者记录。下架或停用后停止新调用，用户仍可通过已有的会话链接打开本人历史对话。

`GET /api/agents/plaza/history` 每次最多返回 12 条本人创建的广场会话，按创建时间倒序。传入本页最后一条会话的 ID 作为 `before` 继续读取。接口只接受本人的广场会话作为游标，下架后仍可读取和打开已有会话。

广场会话保留创建时的名称、简介和欢迎语。每次提交使用当时已上架的执行配置，并在运行审计中记录发布版本。名称、简介和欢迎语不参与执行配置比较。模型、提示词等执行配置变更后，请重新发送尚未开始的旧请求。绑定知识库时，平台还会核对上架版本。即便只改了名称，更新上架后也可能需要重新发送。若原会话已引用旧版知识来源，请新建会话。已下架版本不接受新消息，已有会话历史仍可查看。
