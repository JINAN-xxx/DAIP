<div align="center">

<h1><img src="./frontend/src/shared/assets/daip-wordmark-large.png" alt="DAIP" width="300" /></h1>

**面向团队的私有化 AI 应用平台**

DAIP 集成模型管理、知识库、智能助手和工作空间，提供网页控制台与 API，支持在团队自己的环境中部署。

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

### 工作台与运行总览

查看模型调用趋势、已确认的 Token、积分消耗、运行提醒和最近使用的资源。个人统计与全平台统计分别授权。[工作台运行总览](docs/api/workbench.md)

![DAIP 工作台](docs/assets/readme/workbench.png)

### 对话与模型

接入 OpenAI 兼容的聊天、Embedding 和 Rerank 模型，集中管理连接和用量。对话支持流式回复、文档与图片附件、重新生成和历史版本切换。长对话按可用上下文预算自动整理摘要。[会话上下文](docs/architecture/chat-context-memory.md)

![DAIP 对话界面](docs/assets/readme/chat.png)

### 知识库与文档解析

用文件夹和成员权限管理资料，通过邀请链接共享知识库。文档经解析、切片和向量化后入库，检索经重排返回文档来源。绑定知识库的助手支持数字引用和原文预览。解析可按部署配置使用本地 MinerU、云端 MinerU 或基础解析。[知识库共享](docs/api/knowledge-sharing.md) · [检索与重排](docs/api/knowledge-retrieval-policy.md) · [文档解析](docs/architecture/document-parsing.md)

### 智能助手与技能

为助手选择模型、提示词、技能与知识库，调试后开启会话，也可授权应用调用。助手可申请上架并向指定范围开放，个人技能获批后可在平台技能目录选用。个人技能支持上传、预检和修订 `SKILL.md` 或 ZIP 包。[智能助手会话](docs/api/assistant-conversations.md) · [技能市场与个人技能](docs/usage.md#技能市场与个人技能)

![DAIP 智能助手目录](docs/assets/readme/agents.png)

![技能市场](docs/assets/readme/skills-market.png)

### 工作空间

上传资料并提交目标，任务 Agent 按需读取文件、维护计划或请求补充信息。启用沙盒并获得相应授权后，可以分析数据、运行技能包脚本并交付可预览、下载的文件。创建时保存首轮技能选择，后续按轮选择技能。任务支持从检查点和工作快照继续，执行记录分别显示命令输出与快照保存结果。部署后也可按需配置公开网页搜索。[工作空间任务 Agent](docs/api/workspace-agent.md) · [工作空间执行环境](docs/deployment/workspace-sandbox.md)

### 平台管理

管理用户、部门、角色、应用和访问密钥，按资源及操作授权。查看 Token 用量、调用记录和审计日志，按需启用积分计费。[菜单与功能入口](docs/usage.md#菜单与功能入口) · [模块与操作权限](docs/api/platform-module-permissions.md)

## 快速启动

需要 Git、Docker Engine、Docker Compose v2.23.1+ 和 Python 3。Windows 可在 WSL 2 的 Linux 终端执行。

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

登录本地平台后，在「凭据管理」添加模型服务，再到「模型目录」接入聊天模型，即可开始对话。使用知识库时，在「知识库 → 默认配置」设置默认 Embedding 和 Rerank 模型。[打开 DAIP](http://127.0.0.1:19080) · [使用与操作](docs/usage.md)

阿里云镜像、HTTPS、工作空间沙盒、已有实例升级和备份见部署文档。[部署指南](docs/deployment.md)

## API 接入

外部请求使用开发接入签发的 Bearer 密钥。模型直调使用平台模型 ID，助手接口使用平台助手 ID。账号须具备「API 调用」权限。平台同时校验密钥的操作能力、被调用对象、应用状态及当前资源权限。

首次执行对象授权迁移 `0044_key_object_grants` 后，请在所属应用重新签发旧版访问密钥并更新客户端。[密钥迁移说明](docs/api/developer-keys.md#已有客户端迁移)

“开发接入 → API 说明”从当前服务的 OpenAPI 加载接口、请求字段、成功响应结构及 curl 示例，分为资源 API 和推理 API；接口深链接保留分组与位置，也可打开 Swagger 在线调试。调用地址使用实际部署入口，下面的本机地址需按部署环境替换。

| 协议入口 | 用途 | 鉴权 |
| --- | --- | --- |
| /api | 网页控制台 | 登录会话 Cookie |
| /v1 | OpenAI 兼容模型直调（Chat Completions 和 Responses）、智能体会话和 MCP 工具网关 | Bearer API Key |
| /api/v1 | 文件、知识库、技能与异步操作 | Bearer API Key、Scope 与资源授权 |

使用同一把密钥调用 `GET /v1/models` 获取可用模型 ID，或通过 `GET /v1/models/{model_id}` 查询授权模型详情。向量接口兼容 OpenAI SDK 默认的 Base64 编码，也支持浮点数组返回和 Token ID 输入。[模型 API 接入指南](docs/api/model-inference.md)

~~~bash
export ORIGIN='http://127.0.0.1:19080'
export API_KEY='你的访问密钥'
export MODEL_ID='平台模型ID'

curl "$ORIGIN/v1/chat/completions" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"model\":\"$MODEL_ID\",\"messages\":[{\"role\":\"user\",\"content\":\"你好\"}],\"stream\":false}"
~~~

智能体调用使用 `POST /v1/agents/{agent_id}/chat/completions`，提交 `user` 和 `message`，通过 `client_request_id` 或 `Idempotency-Key` 传入本轮 UUID。首轮创建会话，续聊沿用返回的 `conversation_id`。助手可以按需查询北京时间或执行已授权的绑定技能脚本，工具后续推理计入本轮 `usage`。生成的文件可凭原密钥、用户和请求编号下载。默认一次请求返回 JSON 或 SSE。知识准备等待超过 30 秒返回 `504`，可沿用原请求体、UUID 和密钥重试。显式发送 `Prefer: respond-async` 可在知识准备阶段收到 `202`，并通过精简回执的 `polling_url` 查询状态和回答。[智能体会话与重试规则](docs/api/assistant-conversations.md)

推理并发达到密钥上限时，接口返回 `429` 和 `Retry-After: 1`。每分钟请求数或 Token 超限时，重试等待时间按下一计数窗口计算。[密钥与限流规则](docs/api/developer-keys.md)

- [推理 API 文档](http://127.0.0.1:19080/docs/inference)
- [资源 API 文档](http://127.0.0.1:19080/docs/resources)
- [资源 API 接入说明](docs/api/resources-v1.md)：上传文件 → 指定知识库入库 → 轮询操作结果 → 检索。

资源变更按接口要求发送 `If-Match`；需要可靠重试的提交生成一次 `Idempotency-Key` 并复用。202 表示已接纳，须按返回的操作地址查询终态；`cancel_allowed` 结合当前权限和任务状态返回。文件下载默认取完整内容，仅明确传入 `Range` 时返回部分字节。

模型用量未知时保留待核对状态，不按零消耗处理。`provider_insufficient_balance` 表示上游模型服务余额不足，应联系管理员处理供应商账号；平台积分余额与上游服务额度分别管理，反复重试不能恢复上游额度。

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

欢迎通过 Issue 或 Pull Request 反馈问题、完善文档和贡献功能。提交前请按[开发指南](docs/development.md)运行对应检查；测试使用独立服务和演示数据。

## 许可证与致谢

项目采用 [MIT License](LICENSE)。再分发时保留原有版权与许可声明。

感谢 RuoYi 与上游前端项目提供的界面基础，以及 FastAPI、Vue、Ant Design Vue、LangChain、Milvus、LightRAG、MinerU 和 OpenSandbox 等项目。第三方代码、模型和容器镜像遵循各自许可证，见[第三方说明](THIRD_PARTY_NOTICES.md)。
