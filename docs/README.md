# 文档

面向使用者、部署者和维护者的当前操作文档。接口字段以运行实例生成的 OpenAPI 为准。

## 使用平台

- [工作台运行总览](api/workbench.md)：真实统计、趋势、提醒与个人资源动态。

- [使用与操作](usage.md)：接入模型、知识入库、智能助手、工作空间与任务恢复。
- [私人智能助手与正式对话](api/assistant-conversations.md)。
- [助手对话附件](api/assistant-attachments.md)：文档、模型支持的图片、历史下载与当前权限校验。
- [工作空间任务 Agent](api/workspace-agent.md)：任务、文件、计划、成果版本、代码执行权限与旧任务只读。
- [后台管理](api/admin-console-ui.md)：当前菜单、账号、角色、应用治理、公告、存储和系统运维。
- [模块与操作权限](api/platform-module-permissions.md)：模块开关、细分操作、凭据隔离及 API 权限边界。
- [模型试用](api/model-trials.md)及[供应商用量](api/model-provider-usage.md)。
- [知识库共享](api/knowledge-sharing.md)及[检索重排策略](api/knowledge-retrieval-policy.md)。

## 开发接入

- [模型 API 接入](api/model-inference.md) · Chat Completions、Responses、工具调用和结构化输出。
- [资源 API](api/resources-v1.md)：文件、知识库、技能和异步操作。
- [访问密钥](api/developer-keys.md)及[应用治理](api/application-governance.md)。
- 实例内 /docs/inference、/docs/resources 提供推理和资源 Swagger。

## 部署与维护

- [部署指南](deployment.md)：初始化、启动、HTTPS、备份、升级和 WSL。
- [综管单点登录与组织同步](deployment/sso.md)
- [工作空间执行环境](deployment/workspace-sandbox.md)：可选 OpenSandbox profile、办公镜像、隔离与恢复。
- [局域网访问](api/lan-access.md)。
- [开发指南](development.md)：源码模式、检查和隔离测试。

## 架构

- [模块与数据流](architecture/README.md)
- [代码规范](architecture/code-standards.md)
- [会话上下文](architecture/chat-context-memory.md)
- [文档解析与 MinerU](architecture/document-parsing.md)
