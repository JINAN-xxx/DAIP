# 多服务器部署

DAIP 支持单机和多服务器两种部署方式。单机继续使用仓库根目录的 `deploy.sh` 或 `dev.sh`。多服务器通过相同的后端和镜像运行独立的数据、应用和任务节点，数据库结构和 API 协议保持一致。

## 推荐四节点

| 节点 | 初期配置参考 | 服务 |
| --- | --- | --- |
| App 1 | 4 核 8 GB | Web、API |
| App 2 | 4 核 8 GB | Web、API |
| Worker | 8 核 16 GB | Worker、OpenSandbox |
| Data | 8 核 32 GB，SSD | PostgreSQL、Redis、业务 MinIO、Milvus 及其 etcd、向量 MinIO |

两个应用节点前使用现有负载均衡或独立入口。所有 API 与 Worker 共享数据库、Redis 队列、原有凭据加密密钥、向量服务及文件存储。浏览器登录会话保存在共享数据库，负载均衡无需配置会话粘滞；每台应用服务器的 Nginx 与 API 之间仍使用各自的内部代理网络。

单个执行节点部署一个沙箱管理服务，所有 Worker 副本连接同一服务。应用节点通过任务节点的只读健康代理查询沙箱可用性。任务执行、取消及沙箱清理由 Worker 完成。当前部署支持多个 Worker 进程及两个应用节点，数据节点与任务节点仍是单点。将来需要多个沙箱管理节点时，须支持沙箱节点归属与按归属回收。

## 网络和配置

准备受保护的内网，不在公网开放数据及沙箱服务。按照实际部署配置云安全组或主机防火墙（Docker 发布的端口也要核验实际访问控制）。

| 入口 | 仅允许的来源 |
| --- | --- |
| App 1 / App 2 Web 端口（默认 19080） | 负载均衡、指定运维来源 |
| Data 5432、6379、9000、19530 | 两个应用节点和任务节点 |
| Worker 沙箱状态端口（默认 19193） | 两个应用节点 |
| Worker 沙箱管理端口（默认 19192） | 本机 Docker 网桥，保持内部绑定 |

Milvus 的 etcd、向量对象存储和业务 MinIO 控制台仍不对其他节点发布。沙箱的出站策略额外禁止任务进程访问数据节点及任务宿主机的私有地址。跨节点传输使用可信隔离网络，跨不可信网络应先建立加密私有链路。使用公司现有负载均衡时，在负载均衡终止 HTTPS 并覆盖客户端提交的转发头，保留真实 Host、X-Forwarded-For、X-Forwarded-Proto，开启长连接和流式转发。入口日志记录请求状态及耗时，避免记录包含分享凭据的原始 URL 和 Referer。

每台服务器在同一版本的仓库根目录将 [节点环境示例](../../deploy/distributed/.env.node.example) 复制到独立的受保护环境文件，如 `deploy/distributed/.env.app1`。真实环境文件不提交 Git。

- 每个节点设置自己的 `CORE_COMPOSE_PROJECT`。App 1 与 App 2 的 `CORE_WEB_BIND` 分别指向本机内网地址，`CORE_WEB_ALLOWED_HOST`、`CORE_PUBLIC_PORT`、`CORE_ALLOWED_ORIGINS` 使用同一对外入口。
- `CORE_LOAD_BALANCER_IP` 填写应用 Nginx 实际接收连接的可信负载均衡 IP。健康检查应携带平台正式 Host，访问 `/health/ready`。
- `CORE_DATA_HOST` 填写数据节点的私有 IPv4 地址，各节点一致。DB 名称、账号、密码、Redis 密码、队列名称、应用文件桶及应用账号、Fernet 密钥均一致。迁移已有实例时沿用原实例配置。
- `CORE_TASK_HOST` 与 `CORE_APP_NODE_1_IP`、`CORE_APP_NODE_2_IP` 填写实际私有 IPv4 地址。Worker 固定连接本机 OpenSandbox，应用通过任务节点状态代理调用 GET 健康及 profile 接口。两端使用相同沙箱 API key。
- 数据节点额外保存向量对象存储、业务 MinIO 管理账号的凭据，应用和任务节点只配置业务文件应用账号。Data 节点使用匹配的数据卷。
- 对旧单机环境迁移时，删除或更新原先针对单机服务 DNS 的 `CORE_DB_HOST`、`CORE_REDIS_HOST`、`CORE_FILES_S3_ENDPOINT`、`CORE_MILVUS_URI` 覆盖项，例如 `http://file-objects:9000`。
- 两个应用节点的 `CORE_DOWNLOADS_DIR`（默认 `/srv/daip-downloads`）放置相同版本的终端安装包，Web 容器只读挂载。更新安装包时两台同步并验证 SHA-256。

## 构建和发布

在有镜像构建能力的机器上，配置同一发布版本的 `CORE_BACKEND_IMAGE`、`CORE_FRONTEND_IMAGE`、`CORE_SANDBOX_MANAGER_IMAGE`、`CORE_SANDBOX_RUNTIME_IMAGE`，使用实际私有镜像仓库地址和不可变发布标签。可将沙箱运行镜像的实际摘要配置为 `CORE_SANDBOX_RUNTIME_REFERENCE`。

```bash
# 在发布构建机执行，使用专用构建环境文件。
# --acr 使用阿里云基础镜像，其他环境按现有镜像源选择。
export COMPOSE_PROFILES=workspace
./deploy.sh --env-file /srv/daip/build.env --acr build api web sandbox-manager sandbox-runtime
./deploy.sh --env-file /srv/daip/build.env --acr push api web sandbox-manager sandbox-runtime
```

后端和迁移复用同一 API 镜像。所有节点使用相同发布版本；不要为每个节点从各自不同的工作副本构建。沙箱基础 Node 镜像可使用 `CORE_SANDBOX_NODE_IMAGE` 指定同版本 Debian 兼容镜像。任务节点还需预拉取所配置的官方 execd 和 egress 镜像。

## 启动顺序

以下命令分别在对应服务器上的仓库根目录执行。

### 1. 数据节点

```bash
./deploy-distributed.sh --env-file deploy/distributed/.env.data data config --quiet
./deploy-distributed.sh --env-file deploy/distributed/.env.data data pull
./deploy-distributed.sh --env-file deploy/distributed/.env.data data up
```

等待数据服务和业务 MinIO 初始化完成。迁移既有数据时，应先按 [备份恢复说明](../deployment.md) 恢复同一停写时点的数据库、Redis、业务与向量存储。还需保留原凭据、队列及数据卷项目名。切换前在独立环境验证恢复，避免新旧平台同时消费同一 Redis 队列或写入同一业务数据库。

### 2. 执行一次数据库迁移

在任务节点使用与正式服务相同的后端镜像及共享数据配置，迁移使用独立的 Compose 项目名。

```bash
./deploy-distributed.sh --env-file deploy/distributed/.env.migration migration pull
./deploy-distributed.sh --env-file deploy/distributed/.env.migration migration migrate
```

已有实例安排停机窗口，迁移前停止旧应用和 Worker。同一数据库只需迁移一次。已有账号不必重新创建。

### 3. 任务节点

```bash
export COMPOSE_PROFILES=workspace
./deploy-distributed.sh --env-file deploy/distributed/.env.worker worker config --quiet
./deploy-distributed.sh --env-file deploy/distributed/.env.worker worker pull
./deploy-distributed.sh --env-file deploy/distributed/.env.worker worker up
```

任务节点同机 Worker 副本数量由 `CORE_WORKER_REPLICAS` 控制。Sandbox 状态代理仅转发两个 GET 接口；完整 Sandbox API 始终使用本机桥接地址。无需工作空间代码执行时可不启用 workspace profile。

### 4. 应用节点

分别准备 `.env.app1` 和 `.env.app2`，绑定各自的私有地址。两台均执行（替换文件名）。

```bash
./deploy-distributed.sh --env-file deploy/distributed/.env.app1 app config --quiet
./deploy-distributed.sh --env-file deploy/distributed/.env.app1 app pull
./deploy-distributed.sh --env-file deploy/distributed/.env.app1 app up
```

首次部署时可在任一应用节点创建管理员。

```bash
./deploy-distributed.sh --env-file deploy/distributed/.env.app1 app exec api daip create-admin --username admin
```

应用节点共享当前可执行 Worker 的心跳状态。如果任务节点不可用，API 就绪检查会返回 503。

### 5. 负载均衡

使用现有负载均衡配置两个应用节点后端，健康检查访问 `/health/ready`。独立 Nginx 可参考 [入口配置示例](../../deploy/distributed/nginx.load-balancer.conf.example)，按实际域名、证书和 IP 配置。

数据节点和应用节点均使用 `ps` 查看健康状态。通过正式入口验证登录、换应用节点访问已有会话、流式对话、知识库检索、文件和终端下载及工作空间沙箱执行。测试其中一个应用节点下线时负载均衡转发到另一个节点。

## 升级与回滚

先构建并发布新版本镜像，在各节点的保护配置中更新一致的 release 标签，提前拉取。若数据库结构变更，必须安排停机、完整备份、停止两台应用及任务节点、执行一次迁移，再按任务节点和应用节点的顺序启动。应用与数据库 schema 严格匹配，不能让不同 schema 的版本混合运行。

升级前保存旧版本的镜像、部署配置和完整数据。新版本启动异常时使用匹配版本和数据恢复，先在独立实例验证。

## WSL 开发与验收

原单机模式无需切换，不使用多服务器配置即可继续开发和测试。需要验证分布式时，可在同一 WSL 内使用四个独立 Compose 项目模拟数据、任务和两台应用节点。使用独立数据库、Redis、业务桶、测试密钥、项目名及端口，给两个应用配置不重叠的内部代理子网。数据节点绑定测试 Docker 网桥地址，各角色通过该地址通信。现有 19080 服务可以继续运行。WSL 的同机端口转发可能改变状态代理所见的来源地址，模拟时允许实际测试网桥地址，生产环境按实际应用节点来源配置。

单机模拟可验证共享会话、数据读写、队列、迁移和应用节点故障切换。真实机器上的路由、防火墙、负载均衡、性能和沙箱跨节点状态访问还需部署验收。
