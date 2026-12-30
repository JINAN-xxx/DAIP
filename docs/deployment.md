# 部署与运维

使用 Docker Compose 部署独立实例。初始化配置、启动服务、创建管理员后，再在网页配置模型与文档解析服务。

在仓库根目录运行：

```bash
./deploy.sh init
./deploy.sh build
./deploy.sh up
./deploy.sh exec api daip create-admin --username admin
```

`init` 只创建新的 `deploy/core/.env.core`，生成各自独立的 PostgreSQL 密码、Redis 密码、Fernet 密钥、向量存储、业务 MinIO 管理凭据及沙盒 API key，权限为 `0600`，拒绝覆盖已有文件。自定义新文件使用 `./deploy.sh --env-file /absolute/path/to/new-core.env COMMAND`；配置字段见[示例配置](../deploy/core/.env.core.example)。脚本显式选择该文件，不读取旧根 `.env`。升级既有配置时，补齐 `CORE_VECTOR_ACCESS_KEY` 和 `CORE_VECTOR_SECRET_KEY` 的独立随机值，保留原数据库密码与 Fernet 密钥。

`CORE_DB_PASSWORD` 与 `CORE_REDIS_PASSWORD` 使用字母、数字、下划线和连字符组成的独立原始口令。`init` 的随机密码符合这一限制。默认网页为 `http://127.0.0.1:19080`，生成的配置显式使用本机 HTTP Cookie 和允许来源。对外提供 HTTPS 时，将 `CORE_COOKIE_SECURE` 设置为 `true`，并按实际访问地址调整 `CORE_ALLOWED_ORIGINS` 和绑定地址。

启动依次等待 PostgreSQL / Redis、Milvus 及其 etcd / 对象存储健康，迁移成功后启动 worker，再等待 API 和网页就绪。管理员必须显式创建，没有固定默认口令。`./deploy.sh down` 保留新实例数据卷；配置校验使用 `./deploy.sh config --quiet`，避免把包含密钥的展开配置输出到日志。

PostgreSQL 的本地套接字和 TCP 连接均使用 SCRAM-SHA-256 认证。Redis 要求密码认证，API、Worker 和健康检查共用实例配置中的 Redis 密码。两个服务仅通过 Docker 网络供应用访问。

升级既有实例时，先在同一环境文件上执行 `./deploy.sh init-redis`，再用该实例原有的 Compose 配置重新创建 PostgreSQL、Redis、API 和 Worker 容器，沿用原数据卷。源码部署使用对应的 `dev.sh`，已有 PostgreSQL 登录角色需具有 SCRAM 密码。

受管文件统一保存到独立业务 MinIO：聊天附件、知识库原文、解析产物以及通过文件接口上传的技能包使用同一私有业务桶。API 与 worker 使用相同的桶和专用应用账号，不挂载业务本地文件卷。业务文件不提供静态直链，下载继续经过身份、当前权限及 SHA-256 完整性校验；模型、会话和资源 API 的文件接口保持原协议。解析临时文件使用容器临时目录。

向量服务固定为 Milvus 2.6.25，配套 etcd 和对象存储使用独立的 `vector-etcd-data`、`vector-objects-data`、`milvus-data` 卷，均不向宿主机发布端口。API / worker 通过内部 `http://milvus:19530` 连接。向量 SDK、模型维度和索引参数由知识模块校验，读取请求不会自动创建索引。

备份应同时保存 PostgreSQL、Redis、业务对象存储 `file-objects-data`、三个向量服务卷、受保护的 `.env.core` 和对应应用镜像。业务 MinIO 使用独立卷及管理凭据，备份时也应停止 `file-objects` 并保存匹配的配置。先停止网页、API 与 worker，再依次停止 Milvus、etcd 和对象存储；确认服务正常退出后复制其卷，并导出数据库和 Redis。数据库中的活动索引版本必须与向量备份对应，不能仅备份 SQL 元数据或单个向量卷。Fernet 密钥和向量存储凭据必须与对应数据一起保留，否则无法读取已存储的凭据或对象。

升级前完成备份；更改配置文件中的数据库密码不会自动修改已初始化 PostgreSQL 用户的密码。恢复时使用匹配的应用版本、完整数据和密钥，在独立实例上验证迁移与健康状态后再开放访问。

## 核对和补齐实例配置

Git 跟踪 [配置模板](../deploy/core/.env.core.example)。每台服务器的 `.env.core` 单独保存，拉取代码后需要主动核对新增字段。在仓库根目录执行以下命令。自定义配置请为每条命令指定同一个 `--env-file`。

```bash
./deploy.sh check-env
./deploy.sh sync-env
./deploy.sh config --quiet
```

`check-env` 只读检查文件，列出缺失的字段名，并提示哪些可选服务尚未填写配置。它不会输出密钥，也不会调用外部服务。按需执行 `sync-env`，只追加模板中缺少的常规配置，保留原有值、空值和自定义字段。项目名、数据库名和账号、文件桶、队列、Web 绑定地址、应用镜像及需生成的凭据由运维人员按原实例核对。已有实例使用原密钥，避免重新初始化。

| 可选功能 | 配置与启用条件 |
| --- | --- |
| 工作空间联网搜索 | 在 `CORE_BOCHA_API_KEY` 填入博查密钥。留空时模型无法调用 `web_search`。超时 `CORE_WEB_SEARCH_TIMEOUT_SECONDS` 默认为 15 秒。 |
| MCP 工具 | 在 `CORE_MCP_ALLOWED_ENDPOINTS` 填入受信任的完整端点地址数组，默认 `[]`。 |
| 知识图谱 | 按下文的图谱运行连接说明创建专用数据库角色，填入 `CORE_GRAPH_DATABASE_URL`。 |

修改上述运行配置后，等待在途任务结束，沿用原部署参数重建 API 和 Worker。使用阿里云镜像的实例运行 `./deploy.sh --acr up --no-deps --no-build --force-recreate api worker`。其他实例使用原来的 Compose 组合。验证搜索时发送一条新消息，在工作空间执行记录中查看「搜索公开网页」。

## 从 DAIP 1.0.0 升级到 1.1.0

沿用原实例的配置和数据卷，备份后同步更新 Web、API 与 Worker。确认迁移服务已执行 `0062_unread_run_results`，该迁移不会把已有对话和任务批量标记为未读。

原有推理和资源 API 地址不变。默认全量文档入口已关闭。登录后从「开发接入 → API 说明」打开分组文档与在线调试。若已收藏旧链接，请更新为 `/api/developer/docs/inference` 或 `/api/developer/docs/resources`。查看文档需要开发接入查看权限。

## 容器名称与既有数据

Compose 默认项目名为 `daip-core`，`./deploy.sh init` 会将该值写入新实例的环境文件。Compose 创建 `daip-core-web-1`、`daip-core-api-1` 等容器，并使用 `daip-core_postgres-data` 等数据卷。可用 `docker compose ls -a` 核对已有项目。

升级时沿用原项目名、数据库账号、业务桶名和密钥。对于使用 `zhiheng-core` 且环境文件中未指定项目名的旧实例，`./deploy.sh` 保留原项目。若直接运行 `docker compose` 组合多个配置文件，请在该实例的环境文件中补上 `CORE_COMPOSE_PROJECT=zhiheng-core`，或沿用原有的 `-p zhiheng-core` 参数。更换项目名会创建另一套容器和数据卷。已有实例如需更换前缀，应安排停机备份并迁移数据库、Redis、MinIO 和向量数据。

后端镜像内的 Python 包和服务启动入口均使用 `daip`。从仍使用 `python -m zhiheng` 的版本升级时，先沿用原部署的环境文件和构建选项重新构建镜像，再启动 API、Worker 和迁移服务。

## 阿里云镜像部署

Linux x86_64 可使用仓库中的 `compose.acr.yaml` 从阿里云公开镜像仓库拉取 Python、Node.js、Nginx、PostgreSQL、Redis、Milvus、etcd 和 MinIO 等依赖。Nginx 默认使用 `registry.cn-hangzhou.aliyuncs.com/ai_docker_ja/daip:nginx-1.30.9-alpine`，可通过 `CORE_NGINX_IMAGE` 指定内网镜像地址。镜像可匿名拉取。API 与网页在部署机器上从源码构建，后端和沙盒使用清华 PyPI 源。

先按首次部署流程初始化配置。如果已有旧版配置，执行 `./deploy.sh init-redis` 补齐 Redis 密码。然后在仓库根目录运行：

```bash
./deploy.sh --acr config --quiet
./deploy.sh --acr build
./deploy.sh --acr up
./deploy.sh --acr exec api daip create-admin --username admin
```

首次部署时创建管理员。使用独立配置文件时，每条命令都带上同一个 `--env-file /absolute/path/to/core.env`。启用工作空间沙盒时，为构建和启动命令设置 `COMPOSE_PROFILES=workspace`，阿里云配置也会为沙盒指定构建基础镜像及 execd、egress 镜像。

## 业务文件统一使用 MinIO

`file-objects` 是独立的业务 MinIO 服务，数据卷为 `file-objects-data`，与 Milvus 的 `vector-objects` 分别维护。`file-objects-init` 是运行后退出的初始化容器：创建私有业务桶、关闭匿名访问，并为 API / Worker 配置桶范围的读写账号。

`CORE_FILES_ROOT_USER` / `CORE_FILES_ROOT_PASSWORD` 仅用于存储管理与初始化；API / Worker 只接收 `CORE_FILES_ACCESS_KEY` / `CORE_FILES_SECRET_KEY`。应用账号不能创建其他桶、修改桶策略或访问 Milvus 的对象存储。桶名由 `CORE_FILES_BUCKET` 指定，新配置使用 `daip-files`，使用 3–63 位小写字母、数字和连字符。

新实例执行 `./deploy.sh init` 时生成两组独立凭据，`./deploy.sh up` 等待业务桶和账号初始化完成后启动 Worker 与 API。已有实例先备份受保护的环境文件，再运行 `./deploy.sh init-minio`；该命令补齐配置，保持已有完整凭据不变，发现不完整的凭据对时拒绝操作。所有实例配置均不进入 Git。

S3 内网地址默认为 `http://file-objects:9000`，不向宿主机发布。管理控制台默认为 `http://127.0.0.1:19001`，由 `CORE_FILES_CONSOLE_BIND` / `CORE_FILES_CONSOLE_PORT` 控制，登录信息从受保护的环境文件读取。需要远程管理时使用 SSH 隧道或受控 HTTPS 入口。API / Worker 的连接、区域、超时通过 `CORE_FILES_S3_ENDPOINT`、`CORE_FILES_S3_REGION`、`CORE_FILES_S3_TIMEOUT_SECONDS` 设置。

运行时只有 MinIO 文件存储，不提供本地后端切换、双写或本地读取兜底。对象存储不可用时返回明确的 503，API 就绪检查同时检查业务桶。`file-objects-data` 必须持久保存，并与数据库、业务 MinIO 配置一起备份。

### 从旧本地文件卷迁移

此过程只用于一次性搬迁既有数据，不保留旧存储运行方式。先备份数据库、旧文件卷及环境配置，然后使用新版本镜像执行下列命令。示例旧卷名为 `zhiheng-core_files-data`，自定义部署需要替换为实际名称。

~~~bash
./deploy.sh init-minio
./deploy.sh build
./deploy.sh run --rm file-objects-init
./deploy.sh stop web api worker
./deploy.sh run --rm --no-deps migrator

# 原文件卷只读挂载到一次性迁移容器，不挂载到 API / Worker。
./deploy.sh run --rm --no-deps \
  --volume zhiheng-core_files-data:/migration-source:ro \
  migrator daip migrate-files --source-root /migration-source --offline

./deploy.sh run --rm --no-deps \
  --volume zhiheng-core_files-data:/migration-source:ro \
  migrator daip migrate-files --source-root /migration-source --offline --verify-only

./deploy.sh up
~~~

使用自定义环境文件时，每条命令都加 `--env-file /absolute/path/to/core.env`；自定义镜像部署时，在环境文件中将 `CORE_BACKEND_IMAGE` 和 `CORE_FRONTEND_IMAGE` 填写为实际已构建的标签。源码模式使用对应的 `dev.sh` 命令，并在依赖变化后重新构建后端镜像。迁移期间保持 API / Worker 停止，验证成功后统一启动新版本。

迁移以数据库中尚未物理清理的文件记录为准，分批检查原始字节和目标对象的大小、SHA-256。文件 ID、对象标识、所有者、ACL、引用和历史会话不变。相同对象可重复校验，不同内容、缺失文件或未完成的物理清理会阻止迁移；已经复制的正确对象保留，修复后可继续。源卷不被修改，可作为离线备份保存；新部署不再声明或挂载该卷。

## 图谱运行连接

LightRAG 使用独立 `CORE_GRAPH_DATABASE_URL`，原生 `postgresql://` 格式；不复用迁移所有者连接，也不读取 SDK 的 PostgreSQL 环境变量。`init` 默认留空，管理员完成独立角色配置后再填写；为空时保持图谱不可用，向量知识库仍可使用。升级前备份原配置，保留数据库与 Fernet 密钥，再添加独立图谱连接。

由管理员在显式迁移完成后配置该登录角色：只授予数据库 CONNECT、`knowledge_graph_sdk` schema 的 USAGE 与其中十张表的 SELECT/INSERT/UPDATE/DELETE，不授予任何 schema CREATE、数据库 CREATE/TEMPORARY、对象所有权、superuser、CREATEDB 或 CREATEROLE。PostgreSQL 默认向 PUBLIC 授予 TEMPORARY，因此独立平台数据库须由管理员显式撤销 PUBLIC 的数据库 CREATE/TEMPORARY 与 public schema CREATE，再授予运行角色所需的窄权限；迁移/API 的数据库所有者权限保持有效。API/worker 初始化只核对实际权限、catalog 和现有索引，缺失时明确拒绝，不自行创建角色、表或索引。图谱角色凭据与数据库、文件、向量卷及应用镜像一起私密备份。

## 工作空间文件执行

普通任务问答不需要沙盒。Python/Shell 和办公文件制作需要可选的 `workspace` profile，它包含独立 OpenSandbox 管理服务与办公运行镜像：

```bash
COMPOSE_PROFILES=workspace ./deploy.sh build sandbox-manager sandbox-runtime
COMPOSE_PROFILES=workspace ./deploy.sh up
```

新配置已生成独立 `CORE_SANDBOX_API_KEY` 和内部访问地址；旧实例需先在受保护的环境文件中补齐，不能复用模型、数据库或 MinIO 密钥。办公镜像和官方 execd、egress 镜像也需在 Docker 守护进程可用。源码模式先完成镜像构建，再使用 `COMPOSE_PROFILES=workspace ./dev.sh up`。

管理服务仅绑定 Docker 网桥地址，API/Worker 通过认证 HTTP 访问；只有管理服务持有 Docker socket。任务输入只读，代码处于独立的非 root 隔离 session，成果与工作快照写入公共 MinIO。临时沙盒卷不替代业务对象存储，也不作为恢复备份。

部署还需为使用者单独授予“工作空间 → 文件处理与代码执行”。升级包含 `0041_work_agent` 迁移与官方 `work_checkpoints`；旧成员任务保留历史只读，新任务使用目标、模型、技能和文件执行流程。配置、隔离条件、限额与清理规则见[工作空间执行环境](deployment/workspace-sandbox.md)，接口见[工作空间任务 Agent](api/workspace-agent.md)。

`0049_settings_permissions` 将系统参数角色授权拆成「知识库默认配置」和「公告展示设置」，保留模块开关和对应操作，并清理未接入业务的存储文件解析权限。升级前备份数据库，待任务结束后停止 API 和 Worker，执行迁移，再以同一版本启动服务。回退到合并授权的旧版本时需要经过核对的角色权限备份。

`0048_admin_skill_library` 将预制技能迁入有效超级管理员 `admin` 的个人库，停用其他账号的预制副本并保留历史记录和修订包。引用已停用副本的助手需调整技能配置。已有平台技能发布数据时，`0047_platform_skills` 会拒绝原地降级。

已存在广场发布数据或广场会话时，`0046_assistant_plaza` 会拒绝原地降级，避免旧版本把广场会话解释成个人会话。优先修复并继续使用新版本。必须回退时，使用升级前的备份恢复到独立实例并确认数据范围。

从 `0044_key_object_grants` 升级会保留现有密钥及授权。来自更早版本的实例会经过 `0044`，原应用访问密钥届时失效，开发者须重新签发并替换客户端配置。上述迁移均保留应用、上游模型连接凭据和历史账务关联。降级至 `0043` 前须撤销所有有效或处于轮换宽限状态的密钥。

## MCP 工具接入

应用至 `0051_operation_permissions` 并同步更新 API、Worker 和前端后，有权限的账号即可打开「资源 → MCP」。没有接入服务时，服务和工具列表均为空。默认配置 `CORE_MCP_ALLOWED_ENDPOINTS=[]` 可以直接启动。

新增 MCP 服务前，在部署环境的 `CORE_MCP_ALLOWED_ENDPOINTS` JSON 数组中添加 API 和 Worker 均可访问的完整 Streamable HTTP 地址，例如 `["https://tools.example.com/mcp"]`。裸进程使用 `ZHIHENG_MCP_ALLOWED_ENDPOINTS`。需要携带凭据时使用受信任的 HTTPS 服务，Bearer Token 在页面单独填写。

在「资源 → MCP → 服务管理」配置连接、同步工具、授予角色及查看调用记录。连接配置、工具授权和调用审计分别授权，旧服务管理权限会迁移至这三项。外部客户端通过开发接入的应用与 Key 使用发布到该应用的工具。

配置变更后，请重新选择工具。服务端工具定义发生变化时，管理员须同步并重新授权。只读声明由 MCP 服务提供，应仅接入受信任的服务，并给其共享凭据配置只读权限。

### MCP 对外出口

同步更新 API、Worker 和前端并迁移至 `0052_mcp_gateway` 后，在「开发接入 → 应用 → MCP 工具」选择本应用要发布的上游工具。发布需要「MCP → 向开发应用发布工具」与「开发接入 → 配置权限」。确认上游操作只读后发布，并在「访问密钥」签发具备「MCP 工具调用」能力且选定具体发布记录的 Key。上游服务继续在「资源 → MCP」维护。

外部客户端配置部署地址的 `/v1/mcp` 路径，使用 Streamable HTTP，并发送 `Authorization: Bearer <平台签发的 Key>`。公网实例使用 HTTPS。服务提供 MCP 握手、工具发现和调用，工具在各自的上游服务执行。

上游明确返回 `readOnlyHint: false` 的工具禁止发布。未声明的工具可在发布时由授权人员审核确认。旧版本无法区分这两种情况，已有工具记录缺少声明状态时先重新同步，再发布。

例如 LangChain 的 MCP 适配器可以使用以下连接配置：

```python
import os

from langchain_mcp_adapters.client import MultiServerMCPClient

client = MultiServerMCPClient({
    "daip": {
        "transport": "streamable_http",
        "url": os.environ["DAIP_MCP_URL"],
        "headers": {"Authorization": "Bearer " + os.environ["DAIP_MCP_KEY"]},
    }
})
tools = await client.get_tools()
```

停用上游服务会暂停调用。撤回工具或重新同步上游工具后，原发布无法再调用。重新发布后，请为新的发布记录签发 Key。请求计入开发应用的资源请求频率限制，调用结果和耗时在 MCP 服务的调用记录中查看。

## 源码模式

先完成镜像构建和配置初始化，再在已安装前端依赖的仓库中启动：

~~~bash
cd frontend
npm ci
cd ..
./dev.sh up
./dev.sh restart-worker
~~~

源码模式用工作副本和环境文件的规范化路径生成 Compose 项目名。新环境使用 `daip-dev-` 前缀，旧配置继续使用 `zhiheng-dev-` 前缀。用 `./dev.sh project-name` 查看选中的项目，使用自定义配置时始终传相同的 `--env-file`。每个项目有独立数据卷。并行运行时，每份配置还应使用不同的网页端口、文件管理端口和登录代理子网（同时调整该子网内 Web、API 的地址）。启用工作空间沙盒时，管理端口和对应 URL 也要区分。

已按旧方式运行的源码项目可以显式接管。在它当前挂载的工作副本中运行：

~~~bash
./dev.sh --attach-existing zhiheng-core ps
./dev.sh --attach-existing zhiheng-core restart-worker
~~~

脚本会核对已有 API 容器的源码、迁移目录和配置路径。不同工作副本、镜像部署、无法确认来源的实例都会拒绝接管。后续对同一已有项目执行 `stop`、`migrate`、`up` 时，继续传 `--attach-existing`。如果还需要接管该实例，使用 `stop` 保留核对来源所需的 API 容器。

前端使用 Vite 热更新，API 使用自动重载；Worker 修改后需重启。源码代理配置由脚本生成，保存在被 Git 忽略的实例目录中。API 与 Worker 必须使用相同的源码、迁移和业务 MinIO 配置。

源码依赖或迁移更新时，先备份，再执行 `./deploy.sh build` 重新构建镜像、`./dev.sh migrate` 显式升级数据库，最后执行 `./dev.sh up`。源码启动会核对镜像依赖与当前 schema；出现不匹配时按这一顺序处理。API 与 Worker 启动不执行迁移。

## 局域网与 HTTPS

新配置默认在 `0.0.0.0:19080` 提供 HTTP。若服务器需要使用 80 端口，将 `CORE_WEB_PORT` 设为 80，并把浏览器实际使用的完整来源加入 `CORE_ALLOWED_ORIGINS`。客户端使用服务器实际 IP 或域名，不使用 0.0.0.0。应用启动后再验证浏览器入口、登录和流式响应。

使用固定 IP 或域名提供服务时，在当前实例的环境文件中设置 `CORE_WEB_ALLOWED_HOST`。填写实际访问的 IP 或域名，省略协议和端口。Web 容器会检查 Host，允许该地址及其 `CORE_WEB_PORT` 端口形式。其他 Host 返回 HTTP 421。反向代理转发请求时应保留配置的 Host。更新后通过原有 Compose 配置重建并启动 `web` 服务。

生产入口由可信反向代理提供 HTTPS，CORE_COOKIE_SECURE=true。数据库、Redis 和向量服务保持内部网络访问。WSL 网络模式、Windows 防火墙和外部路由分别决定跨设备连通性，见[局域网访问](api/lan-access.md)。

也可由 DAIP 的 Nginx 直接提供 HTTPS。使用 Docker Compose 2.24.4 或更新版本，在实例环境文件中设置 `CORE_TLS_CERT_FILE` 和 `CORE_TLS_KEY_FILE` 为服务器证书链及私钥的绝对路径，并将真实的 HTTPS 来源加入 `CORE_ALLOWED_ORIGINS`。证书须覆盖客户端访问的域名或 IP，使用内部 CA 时由各客户端信任该 CA。

在仓库根目录生成包含 TLS 配置的 Web 镜像，并带上 HTTPS 组合配置启动。

```bash
./deploy.sh build web
export CORE_ENV_FILE="$PWD/deploy/core/.env.core"
COMPOSE_DISABLE_ENV_FILE=1 docker compose --env-file "$CORE_ENV_FILE" \
  -f compose.yaml -f deploy/core/compose.https.yaml up -d --wait
```

此组合配置在原端口提供 HTTPS，并为登录 Cookie 启用 Secure。网页、推理 API、资源 API 和 MCP 共用同一个 HTTPS 入口。客户端把 Base URL 改为 `https://`，沿用原来的路径和 API Key。

## 平台说明入口

平台账号菜单的「平台说明」默认在新标签页打开使用指南目录 `/guide/intro/index.html?v=2`。产品介绍仍可通过 `/guide/` 或指南首页的「产品介绍」访问。说明页支持免登录访问。说明页的「进入平台」链接返回当前站点根路径 `/`。两个方向都沿用浏览器当前的协议、域名和端口。

说明站由 `frontend/public/guide/` 随 Web 镜像构建发布。拉取新代码后，使用实例现有的 Compose 组合重新构建并启动 `web`。此前整站挂载到 `/usr/share/nginx/html/guide` 的实例，移除该条挂载后即可使用镜像里的说明站。

需要提供 Windows 客户端下载时，把安装包 `DAIP-MAMA-v1.0.exe` 放到服务器的 `/srv/daip-downloads/`，并为 Web 服务追加只读挂载。上传完成后，首页会显示下载按钮。

```yaml
services:
  web:
    volumes:
      - /srv/daip-downloads:/usr/share/nginx/html/guide/downloads:ro
```

文档单独托管时，在实例的环境文件中设置完整地址，例如 `CORE_GUIDE_URL=https://guide.example.com/`。重新构建并启动 Web 服务后，菜单会打开该地址。源码模式重建 `ui-source` 容器即可读取新值。生成独立说明站时，可设置 `DAIP_PLATFORM_URL` 为平台的完整地址，作为「进入平台」的跳转目标。

## Windows / WSL

在 Linux 文件系统中克隆仓库，并在 WSL 内执行部署命令。Docker 守护进程和 WSL 需要持续运行；浏览器启动不能替代服务启动。

可选的 Windows 启动辅助脚本需要明确传入发行版和实际 Linux 项目路径：

~~~powershell
powershell -File tools/start-platform.ps1 -Distribution Ubuntu-22.04 -LinuxProject /opt/daip
~~~

请把示例路径替换为自己的克隆目录。脚本优先识别 `daip-core`，也可通过 `-ComposeProject zhiheng-core` 或自定义项目名选择已有实例。该脚本维持 WSL 会话并启动已有平台容器，不安装 Docker、不创建系统计划任务。休眠、系统重启和 Docker 重启后，应重新核对健康状态。

## 排障

~~~bash
./deploy.sh ps
./deploy.sh logs --tail 100 api worker web
curl --fail http://127.0.0.1:19080/health/live
curl --fail http://127.0.0.1:19080/health/ready
~~~

- 502：代理已响应，但上游 API 或前端尚未就绪；先检查容器与启动日志。
- 503：检查数据库迁移、Redis 和 Worker 心跳，等待依赖完成启动。
- 本机可访问、其他设备超时：检查监听地址、WSL 转发、防火墙和实际访问 IP。
- 文档解析不可用：检查解析地址、Key 与配置页状态。官方 MinerU 使用 /api/v4；本地服务使用自部署 V1 Tasks 接口。
- 模型调用失败：根据运行记录核对服务连接、模型授权、输出限制和供应商错误。提交结果未知时先查原任务，避免重复调用。
- 工作空间文件执行不可用：核对 `workspace` profile、独立沙盒 API key、运行镜像、管理服务保护检查及用户的代码执行权限；沙箱暂不可用时，普通问答和资料阅读仍可使用。

升级前保存完整备份，使用匹配的配置和应用版本执行迁移。查看当前迁移版本以实际源码和迁移结果为准；不要根据文档中的旧版本号跳过迁移。
