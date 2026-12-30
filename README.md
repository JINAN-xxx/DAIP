<div align="center">

<h1><img src="./frontend/src/shared/assets/daip-wordmark-large.png" alt="DAIP" width="300" /></h1>

**面向团队的私有化 AI 应用平台**

团队可以在自己的环境中部署 DAIP，接入模型、维护知识库、共享智能助手。用户可在工作空间处理资料、确认方案并下载成果，也可安排定时任务。业务系统可通过 API 调用模型、助手和已授权资源。

[Gitee](https://gitee.com/cyhja/DAIP) · [技术架构](#技术架构) · [核心功能](#核心功能) · [快速启动](#快速启动) · [API 接入](#api-接入) · [使用文档](docs/README.md) · [部署指南](docs/deployment.md) · [开发指南](docs/development.md)

![MIT License](https://img.shields.io/badge/License-MIT-blue.svg)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Vue](https://img.shields.io/badge/Vue-3-42B883?logo=vuedotjs&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-Strict-3178C6?logo=typescript&logoColor=white)
![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

</div>

## 技术架构

![DAIP 系统架构图](docs/assets/readme/system-architecture.png)

Vue 3 前端通过 FastAPI 使用平台服务。后端采用模块化单体，独立 Worker 处理模型生成、文档解析和索引任务。PostgreSQL 保存业务数据和运行状态，Redis 与 ARQ 管理任务队列，MinIO 保存文件，Milvus 提供向量检索。对话与工作空间使用 LangChain 编排，工作空间可按需通过 OpenSandbox 隔离执行代码。[详细架构与模块边界](docs/architecture/README.md)

## 核心功能

以下截图中的账号、业务数据和用量仅供演示。页面入口随账号权限而变化。

### 工作台与运行总览

查看模型调用趋势、已确认的 Token、积分消耗、运行提醒和最近使用的资源。个人统计与全平台统计分别授权。[工作台运行总览](docs/api/workbench.md)

![DAIP 工作台](docs/assets/readme/workbench.png)

### 模型接入与对话体验

在「凭据管理」保存服务商连接，在「模型目录」接入聊天、向量（Embedding）和重排（Rerank）模型。连接管理、模型配置和模型试用分别授权。

「对话体验」支持流式回复、重新生成和历史版本切换。长对话会按可用上下文预算自动整理摘要。对话、智能助手会话和工作空间都可以通过「＋」添加附件，也可以直接拖入文件或在输入框中粘贴。[会话上下文](docs/architecture/chat-context-memory.md)

![DAIP 对话体验](docs/assets/readme/chat.png)

### 知识库与文档解析

通过文件夹整理资料，用邀请链接添加成员。所有者可指定维护人增删资料、调整切片和模型配置、重建索引。删除整库和管理成员仍由所有者负责。文档在后台解析并入库后，可测试检索效果，查看命中片段和来源。部署时可选用本地 MinerU、云端 MinerU 或基础解析。[知识库共享](docs/api/knowledge-sharing.md) · [检索与重排](docs/api/knowledge-retrieval-policy.md) · [文档解析](docs/architecture/document-parsing.md)

![差旅报销助手引用知识库中的制度原文](frontend/public/guide/assets/knowledge-tour.webp)

### 智能助手与技能

在「智能助手 → 我的助手」新建助手，选择模型、编写提示词，按需绑定技能和知识库。保存后可在「配置调试」中验证回答。助手按需执行已授权的技能脚本时，可以查看执行结果、错误信息和生成的文件。启用助手后即可开始正式对话。通过 API 调用时，需绑定本人已启用的应用并签发相应密钥，无需先上架。[智能助手会话](docs/api/assistant-conversations.md)

要与团队共享，在「我的助手 → 更多操作」选择「申请上架」。审批人核对配置并确定可见范围后，获授权的成员可在「助手广场」使用。修改个人配置后，需选择「申请更新」并再次通过审批，广场才会使用新配置。

上架带有知识库的助手时，申请人需拥有相应知识库，并确认允许指定范围内的用户通过助手检索。勾选「允许展示来源」后，可见范围内的用户还能看到命中文档名和引用片段。预览或下载完整原文仍需相应的知识库权限。

![DAIP 助手广场](docs/assets/readme/agents.png)

在「我的技能」上传 `SKILL.md` 或 ZIP 技能包，预检、确认安装并启用后，可在对话、智能助手和工作空间中选用。个人技能经上架审批后进入「平台技能」，后续更新也需重新审批。[查看我的技能界面](docs/assets/readme/skills-mine.png)

![DAIP 平台技能](docs/assets/readme/skills-market.png)

### 工作空间与定时任务

选择支持工具调用的聊天模型，上传资料并说明目标。例如，上传两份销售月报，要求按区域汇总变化并导出差异清单。如果缺失数据会影响结论，助手可以通过卡片请你补充信息、选择方案或确认计划。

展开每轮回复上方的「执行记录」可回看步骤、耗时和工具结果。任务暂停时，可核对已完成的工作和可用文件，再从保存处继续。对话体验和工作空间都有新结果提醒。

运行代码或技能脚本需要启用 OpenSandbox，并授予用户代码执行权限。可选「按需确认」或「授权内自动」，两种模式下本轮首次执行代码前都需要获得沙盒授权。公开网页搜索需单独配置。[工作空间任务](docs/api/workspace-agent.md) · [工作空间执行环境](docs/deployment/workspace-sandbox.md)

![工作空间按区域比较销售月报，显示执行记录和可下载的差异清单](frontend/public/guide/assets/workspace-tour.webp)

在「工作空间 → 自动化任务 → 新建计划」选择模型，填写任务指令，按需添加技能。计划按北京时间每天或每周指定一天执行。

也可以在工作空间对话中提出「每周一上午 9 点生成一份周会提纲」。收到草稿后，点击「打开计划」，**核对并保存后计划才会生效**。每次执行都会创建独立任务，可从「运行记录」查看结果。[自动化任务](docs/api/workspace-agent.md#自动化任务)

### MCP 工具接入

在「资源 → MCP」连接上游服务并同步工具。需要向外部系统提供只读工具时，在「开发接入」的应用中发布工具，再为密钥授权具体发布项。客户端通过 `/v1/mcp` 发现和调用工具，实际操作由上游 MCP 服务执行。[接入与发布 MCP 工具](docs/deployment.md#mcp-工具接入)

### 平台管理与个人权限

管理员按角色分配模块和操作权限。获授权的主管可在「用量与调用 → 部门用量」查看成员用量占比和调用明细。统计范围可限定在本部门，也可包含下级部门。平台可按需启用积分计费。[菜单与功能入口](docs/usage.md#菜单与功能入口) · [模块与操作权限](docs/api/platform-module-permissions.md)

应用所有者管理本人的应用和访问密钥。超级管理员可在「后台管理 → 用户管理 → 应用治理」调整应用容量与启停状态，不能代签他人密钥或读取他人的私有会话和工作任务。[应用治理与个人隔离](docs/api/application-governance.md)

## 快速启动

首次部署需要 Git、Docker Engine、Docker Compose v2.23.1+、Python 3 和 curl。Windows 可在 WSL 2 的 Linux 终端执行。已有实例请先阅读[升级说明](#已有实例升级)。

~~~bash
git clone https://gitee.com/cyhja/DAIP.git
cd DAIP

./deploy.sh init
./deploy.sh build
./deploy.sh up

./deploy.sh ps
curl --fail http://127.0.0.1:19080/health/ready
~~~

健康检查返回 `{"status":"ok"}` 后，创建管理员并按提示设置密码。

~~~bash
./deploy.sh exec api daip create-admin --username admin
~~~

### 完成第一次对话

1. [登录 DAIP](http://127.0.0.1:19080)，打开「凭据管理 → 新增凭据」，保存模型服务地址和访问凭据。
2. 在「模型目录 → 接入模型」选择已保存的连接，填写服务商的聊天模型标识并启用模型。
3. 有「试用与连接测试」权限时，可在模型详情点击「测试模型」，输入一个问题验证回复。每次测试独立执行，实际调用会记录用量。[模型试用说明](docs/api/model-trials.md)
4. 在「对话体验」选择该模型，发送第一条消息。需要知识库时，先接入向量和重排模型，再到「知识库 → 更多操作 → 默认配置」设置默认模型。

账号菜单中的「平台说明」提供图文教程，也可在当前实例地址后加 `/guide/` 打开[产品介绍](http://127.0.0.1:19080/guide/)。[使用与操作](docs/usage.md) · [阿里云镜像部署](docs/deployment.md#阿里云镜像部署) · [局域网与 HTTPS](docs/deployment.md#局域网与-https)

### 已有实例升级

升级前备份数据和环境配置，沿用原项目名、数据卷和密钥，按[部署指南](docs/deployment.md)完成数据库迁移并同步更新前端、API 和 Worker。

仅当首次执行 `0044_key_object_grants` 时，迁移会撤销旧版访问密钥。迁移前完成或取消在途调用，迁移后由应用所有者重新签发密钥并更新客户端。已完成此迁移的实例可继续使用原有对象授权密钥。[密钥迁移说明](docs/api/developer-keys.md#已有客户端迁移)

## API 接入

登录后，具有「开发接入」查看权限的用户可在「开发接入 → API 说明」查看分组文档、复制 curl 示例或打开在线调试。下方链接与命令使用本机默认地址，远程部署时请替换为实际入口。

| 入口 | 适用范围 | 鉴权 |
| --- | --- | --- |
| `/api` | 网页控制台，包括模型试用、工作空间和自动化任务 | 登录会话 Cookie 与角色权限 |
| `/v1` | 模型调用、智能体调用与会话管理、MCP 工具网关 | Bearer 密钥及模型、智能体或工具授权 |
| `/api/v1` | 文件、知识库、个人技能和异步操作 | Bearer 密钥、应用资源授权及当前资源权限 |

在「开发接入」新建或选择本人应用，进入「访问密钥 → 创建密钥」，勾选操作能力和目标对象。调用账号需具备「API 调用」权限。平台还会检查应用状态、密钥有效期、限额及当前资源权限。明文密钥仅在签发成功时显示一次，请保存在调用方服务端。[访问密钥管理](docs/api/developer-keys.md)

### 调用模型

为密钥勾选「模型调用」并选择目标聊天模型。以下 Bash 示例先列出该密钥可调用的模型，再提示输入聊天模型的 `data[].id`。也可通过 `GET /v1/models/{model_id}` 查询指定模型。

~~~bash
(
  ORIGIN='http://127.0.0.1:19080'
  read -rsp '输入应用访问密钥并回车 ' API_KEY
  printf '\n'
  curl -fsS "$ORIGIN/v1/models" -H "Authorization: Bearer $API_KEY" || exit 1
  printf '\n'
  read -rp '输入聊天模型的平台 UUID ' MODEL_ID

  curl -sS "$ORIGIN/v1/chat/completions" \
    -H "Authorization: Bearer $API_KEY" \
    -H "Content-Type: application/json" \
    -d "{\"model\":\"$MODEL_ID\",\"messages\":[{\"role\":\"user\",\"content\":\"你好\"}],\"stream\":false}"
)
~~~

平台支持 OpenAI 兼容的 Chat Completions 和 Responses。多轮直调由客户端携带历史。向量接口支持 Base64 和浮点数组返回，重排接口按相关性返回候选结果。[模型 API 接入指南](docs/api/model-inference.md) · [推理 API 文档](http://127.0.0.1:19080/api/developer/docs/inference)

### 调用智能体

使用获准调用目标助手的应用密钥请求 `POST /v1/agents/{agent_id}/chat/completions`。调用方服务端负责验证终端用户身份。

- **首轮请求**需要提交稳定的用户标识 `user` 和本轮问题 `message`，通过 `client_request_id` 或 `Idempotency-Key` 传入本轮 UUID。省略 `conversation_id`，平台会创建会话。
- **续聊时**沿用相同的 `user` 和服务端返回的 `conversation_id`，每个新回合使用新的 UUID。平台管理会话历史和摘要。
- **同步调用**默认在同一次请求中返回 JSON，设置 `stream: true` 可接收 SSE。知识准备等待超过 30 秒时，尚未开始响应的请求返回 HTTP 504，已开启进度流的请求通过 SSE 返回错误。重试同一回合时沿用原密钥、原请求体和原 UUID。
- **内置工具**可按需查询北京时间或执行已授权的技能脚本。本轮 `usage` 汇总首次推理和工具调用后的推理用量。下载生成的文件时，请使用原密钥、原 `user` 和本轮请求编号。[工具调用与文件下载](docs/api/assistant-conversations.md#通过对话使用时间和技能脚本)
- **断线重试**时先查询原回合。生成期间已登记成果文件的回合会继续执行，完成后可用相同请求取回原文件。尚未登记文件时，断线会请求取消在途生成。
- **异步查询**需显式发送 `Prefer: respond-async`。若需知识准备，按 HTTP 202 回执中的 `polling_url` 使用原密钥查询状态和回答。

[智能体会话与重试规则](docs/api/assistant-conversations.md) · [流式进度与用量](docs/api/assistant-conversations.md#流式进度与用量)

### 接入资源

操作已有文件、知识库或个人技能时，先在应用的「资源授权」中关联对象，再为密钥选择具体操作。创建新资源需授予对应的创建权限。[资源 API 接入说明](docs/api/resources-v1.md) · [资源 API 文档](http://127.0.0.1:19080/api/developer/docs/resources)

文件入库时，先上传文件，再指定目标知识库。收到 HTTP 202 后，按 `Location` 查询任务状态，成功后再检索。资源变更按接口要求发送 `If-Match`。需要可靠重试的提交应复用原 `Idempotency-Key` 和业务参数。

### 限流与用量

推理并发达到密钥上限时，接口返回 HTTP 429 和 `Retry-After: 1`。每分钟请求数或 Token 超限时，重试等待时间按下一计数窗口计算。[密钥与限流规则](docs/api/developer-keys.md)

服务商未返回用量时，平台保留待核对状态。`provider_insufficient_balance` 表示上游服务商余额不足，请联系管理员检查服务商账号。平台积分余额与上游服务额度分别管理。[模型用量记录](docs/api/model-provider-usage.md)

## 开发与文档

### 仓库结构

~~~text
backend/
  src/daip/api/            Console、推理、资源三组 HTTP 协议
  src/daip/application/    用例、事务和跨模块协作
  src/daip/modules/        领域规则、数据访问与公开接口
  src/daip/infrastructure/ 外部服务适配与沙盒访问
  src/daip/bootstrap/      应用装配与启动检查
  src/daip/runtime/        持久运行、租约与 Outbox
  src/daip/worker/         独立任务执行与恢复
  migrations/              数据库迁移
  tests/                   单元与集成测试
frontend/
  src/app/                 入口、路由和导航外壳
  src/modules/             业务页面、组件和 API 客户端
  src/shared/              通用组件、权限、HTTP 和样式
  tests/                   核心与浏览器回归
deploy/core/               Compose、环境示例和源码模式配置
deploy/sandbox/            独立管理服务与办公运行镜像
docs/                      使用、API、架构和开发文档
tools/                     架构、打包检查及源码导出工具
compose.yaml               根部署组合配置
deploy.sh / dev.sh         镜像部署 / 源码运行入口
~~~

- 平台使用、后台管理和权限配置。[文档总览](docs/README.md)
- 镜像部署、升级、备份与恢复。[部署指南](docs/deployment.md)
- 本地源码运行、测试和打包。[开发指南](docs/development.md)
- 数据流、模块职责与依赖方向。[架构与模块边界](docs/architecture/README.md) · [代码规范](docs/architecture/code-standards.md)

## 参与贡献

欢迎通过 Issue 或 Pull Request 反馈问题、完善文档和贡献功能。提交前请按[开发指南](docs/development.md)运行对应检查。测试使用独立服务和演示数据。

## 许可证与致谢

项目采用 [MIT License](LICENSE)。再分发时保留原有版权与许可声明。

感谢 RuoYi 与上游前端项目提供的界面基础，以及 FastAPI、Vue、Ant Design Vue、LangChain、Milvus、LightRAG、MinerU 和 OpenSandbox 等项目。第三方代码、模型和容器镜像遵循各自许可证，见[第三方说明](THIRD_PARTY_NOTICES.md)。
