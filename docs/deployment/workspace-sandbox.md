# 工作空间执行环境

工作空间复用平台模型、权限、计费、任务运行和 MinIO 文件服务。Python 与 Shell 在独立的 OpenSandbox 环境执行，API / Worker 通过认证 HTTP 接入管理服务。

## 组成与版本

- `opensandbox==1.2.1`：平台内的官方 Python SDK。
- `opensandbox-server==1.2.1`：独立管理服务镜像 `daip-sandbox-manager:1.2.1`，使用单独的 Python 环境。
- `opensandbox/execd:release-1.2.1`：提供执行与进程隔离程序；仅拉取此镜像还不具备办公 Python 环境。
- `opensandbox/egress:release-1.2.1`：官方出口服务，为任务容器提供出站网络和 DNS，出站默认允许访问各域名。
- `daip-workspace-runtime:0.2.0`：办公执行镜像，预装 NumPy、Pandas、OpenCV headless、Matplotlib、Pillow 及表格、Word、PDF 依赖，另含 LibreOffice、中文字体和 Node.js 24。

运行镜像基础 Python 镜像固定摘要，Python 依赖由 `deploy/sandbox/runtime/requirements.in` 声明，`requirements.lock` 锁定全部直接、间接依赖与文件哈希。构建通过 `--require-hashes --only-binary=:all:` 安装，并运行图片、表格、Word、PDF 与 Matplotlib 校验；验证后的环境清单位于镜像内 `/opt/zhiheng/runtime-manifest.json`。

更新依赖时，在 Python 3.12 环境使用 `uv pip compile deploy/sandbox/runtime/requirements.in --universal --python-version 3.12 --generate-hashes --no-emit-index-url --output-file deploy/sandbox/runtime/requirements.lock` 重新生成锁文件，再构建并验证镜像。

镜像标签可通过 `CORE_SANDBOX_*_IMAGE` 指定。使用镜像仓库镜像站时，应填写实际拉取的完整镜像名。发布环境可设置 `CORE_SANDBOX_RUNTIME_REFERENCE`，让 API / Worker 使用不可变镜像引用；注册表镜像使用 `repository@sha256:...`，本地 Docker 可使用镜像 ID。构建仍使用 `CORE_SANDBOX_RUNTIME_IMAGE` 标签，重建后先验证再更新运行引用。额外依赖仍由现有 `packages` 通道按需准备；本期没有增加派生镜像构建服务、预热池或持久 Python 内核。

## 启用

真实配置保存在被 Git 忽略的 `deploy/core/.env.core`。为沙盒使用独立随机 `CORE_SANDBOX_API_KEY`，不要复用数据库、模型或对象存储密码。需要启用的实例设置：

```dotenv
CORE_SANDBOX_URL=http://host.docker.internal:19192
CORE_SANDBOX_RUNTIME_IMAGE=daip-workspace-runtime:0.2.0
CORE_SANDBOX_MANAGER_IMAGE=daip-sandbox-manager:1.2.1
CORE_SANDBOX_EXECD_IMAGE=opensandbox/execd:release-1.2.1
CORE_SANDBOX_EGRESS_IMAGE=opensandbox/egress:release-1.2.1
CORE_SANDBOX_PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
```

从仓库根目录执行：

```bash
COMPOSE_PROFILES=workspace ./deploy.sh build sandbox-manager sandbox-runtime
COMPOSE_PROFILES=workspace ./deploy.sh up
```

源码模式先完成上述镜像构建，再运行 `COMPOSE_PROFILES=workspace ./dev.sh up`。`deploy.sh init` 为新实例生成独立沙盒 API key；已有配置需手动补齐，不覆盖旧密钥。管理服务是可选的 `workspace` profile；未启用时，核心平台配置仍可校验，普通对话、助手和工作空间普通问答不依赖沙盒。代码执行还需要单独授予 `platform:work:execute_code`。任务接口与恢复见[工作空间任务 Agent](../api/workspace-agent.md)。

管理服务采用 host 网络，只绑定 Docker 默认网桥的网关地址，默认端口 19192，不绑定局域网地址。API / Worker 通过 `host.docker.internal:host-gateway` 访问。官方 SDK 使用经认证的服务端代理访问执行端口；这些端口也只发布在 Docker 网桥地址上。外部不需要开放执行端口。

`CORE_SANDBOX_DNS_SERVERS` 用于出口侧车。WSL 的 DNS 隧道地址通常只供宿主进程使用，无法直接供默认 Docker 网桥容器访问。示例使用公共解析器 `223.5.5.5,1.1.1.1`；企业内网可填写从 Docker 网桥可访问的企业 DNS。

智能助手可执行绑定技能包内的 Python、Shell 和 Node.js 脚本。Node.js 支持 `.js`、`.mjs`、`.cjs`。脚本使用沙盒内的可写副本存放包内缓存，交付文件写入 `/workspace/outputs/`。已有部署通过 `COMPOSE_PROFILES=workspace ./deploy.sh build sandbox-runtime` 重建运行镜像，随后让 API 和 Worker 使用该镜像。可通过 `CORE_SANDBOX_NODE_IMAGE` 指定带有兼容 Linux 二进制文件的 Node.js 镜像。

## 隔离与容量

管理服务属于可信控制面，只有它挂载 Docker socket。API、Worker 和任务容器均不挂载此 socket，也不把模型、数据库、MinIO 或管理服务凭据传入任务环境。

每轮任务创建一个临时容器。模型代码通过官方 `execd` strict isolated session 运行，使用独立 user namespace 和 PID / mount namespace，进程内 UID/GID 为 10001，实际有效能力集为 0。输入资料使用只读绑定；只有任务工作目录和临时目录可写。源码、文件解析器、环境准备器和监督器来自固定镜像；所有可信 Python 启动器均使用绝对路径与 `-I`，防止工作目录模块和环境变量劫持。

Python 和 Shell 脚本通过各自任务容器的 Docker 网桥访问网站、业务 API 和依赖服务。各任务的执行与管理端口单独隔离。平台准备 Python 依赖和脚本中的 pip 共用清华镜像，部署时可用 `CORE_SANDBOX_PIP_INDEX_URL` 改用其他 HTTPS 包索引。升级时同步重建管理镜像和运行镜像，并让 API 与 Worker 使用新版本。

Docker 模式在 ext4 上不能使用 overlay2 `storage-opt` 写入配额。本部署对官方 Docker host-config 增加小范围保护钩子，使用内核实际限制的 tmpfs：工作目录默认 1 GiB，临时目录与私有快照目录各 128 MiB。isolated session 的私有 `/tmp` 位于受限的外层临时 tmpfs 中。并发、CPU、内存、PID 数、单步超时、输出长度、单文件 20 MiB、快照 64 文件 / 100 MiB 等约束同时生效。

官方 isolated session 需要 Linux user namespace 支持和 `bootstrap.execd.isolation=enable`。其外层 execd 容器按官方机制取得 `SYS_ADMIN` 与 mount 所需的 seccomp / AppArmor 配置；模型进程处于另一个受限 namespace，不保留这些权限。此机制是 Linux 进程隔离，不宣称硬件虚拟机级别的保护。缺少隔离能力时明确拒绝执行，不降级在宿主机运行。

`CORE_SANDBOX_MAX_CONCURRENT` 控制工作空间的沙盒并发上限，`CORE_ASSISTANT_SANDBOX_MAX_CONCURRENT` 控制智能助手的技能脚本沙盒并发上限。两个入口各有 4 个默认名额，实际执行时按需创建沙盒。工作空间任务并发还受 Worker 数量和每个 Worker 的 `CORE_WORKER_WORKSPACE_SLOTS` 限制。修改上限后，重新创建 API 与 Worker 容器使其读取新配置。

## 文件与恢复

正式输入、成果和跨轮工作快照统一经过文件服务存入 MinIO。沙盒 tmpfs 只承担执行现场；依赖虚拟环境和 wheel 暂存是可重建缓存，不进入任务工作快照。常用绘图与数据处理库随镜像预装，任务无需先联网安装；其他 Python 依赖仍通过 `packages` 由平台准备。模型只接收必要的执行输出与精简的依赖错误，完整环境清单和错误日志保存在执行记录，可按需读取。工作目录允许执行映射，使按需安装的 OpenCV 等本地扩展可以加载；仍保留 `nosuid`、`nodev`、隔离用户、只读输入和目录大小限制。

`collect_outputs()` 与 `snapshot_files()` 会先销毁当前隔离进程 namespace，停止其后台子进程，再采集固定字节。之后仍可在同一个临时容器内创建新的隔离 session 继续修正文件。正式结束、取消或失败时才销毁整个容器。

成果格式检查、Word / Excel 转 PDF 和图片预览在新的非 root、无网络隔离 session 中执行。预览按固定字节返回，由平台保存至 MinIO 并执行同样的资源权限校验。最多转换前五个 Office 成果，PDF 预览最多前六页；结构检查与预览生成不代表业务数字或视觉排版已经自动证明正确。

对于同一输入路径，重复提供相同字节可安全复用；不同字节会被拒绝。采集拒绝符号链接、非普通文件、越界路径和超限文件，并对传输后的字节重新校验 SHA-256。

管理服务增加受同一 API key 保护的 `/platform/profile` 与 `/platform/sandboxes/{id}/residue`。前者报告实际保护配置；后者仅清理该沙盒编号所对应的官方出口侧车和带 server 所有权标记的 runtime volume。平台在主体容器消失后继续确认这些附属资源回收；不能确认时保留清理中状态，不把 404 当成全部进程已回收。

## 验证

基础测试不需要真实模型或管理服务：

```bash
cd backend
python -m pytest tests/unit/test_sandbox_adapter.py -q
```

真实执行测试使用独立的管理服务，设置 `ZHIHENG_TEST_SANDBOX_URL`、`ZHIHENG_TEST_SANDBOX_API_KEY` 和可选 `ZHIHENG_TEST_SANDBOX_IMAGE` 后执行：

```bash
python -m pytest tests/core/integration/test_workspace_sandbox.py -q
```

覆盖真实文件制作与 PDF 预览、快照恢复、只读原件、路径与符号链接、非 root、无能力集、公网访问、管理端口隔离、实际 scratch 容量、超时、取消、依赖安装和工作目录模块遮蔽。

另有 `tests/core/integration/test_work_agent_execution.py` 通过公共工作空间 API、真实 ARQ、官方 LangChain/PostgreSQL checkpoint 和原生计量运行完整任务。Office 用例要求三个 `ZHIHENG_TEST_SANDBOX_*` 变量全部提供，验证 Excel/Word 制作、PDF 预览、续写与旧版本字节保持。该层模型端使用测试专用 OpenAI 兼容 HTTP 服务，不表示真实云端模型已验证。

发布前从仓库根目录运行 `bash tools/verify-core.sh workspace-sandbox`。除上述三个沙盒变量，须提供独立测试实例的 `ZHIHENG_TEST_DATABASE_URL`、`ZHIHENG_TEST_REDIS_URL`、`ZHIHENG_TEST_S3_ENDPOINT`、`ZHIHENG_TEST_S3_ACCESS_KEY`、`ZHIHENG_TEST_S3_SECRET_KEY`。数据库账号需允许测试夹具创建和删除临时数据库，对象存储需允许创建和清理临时桶。模型使用本地测试端，命令拒绝 `ZHIHENG_TEST_LIVE_MODEL_CONFIG`。缺少配置、用例被跳过或未完成都会让验收失败。

GitHub 的 `Workspace Sandbox Release Acceptance` 手动工作流从受保护的 `workspace-sandbox-acceptance` 环境读取这些配置。端点和凭据使用环境密钥，`ZHIHENG_TEST_SANDBOX_IMAGE` 使用环境变量，并指定待发布镜像的不可变引用。运行器须能访问独立测试服务。Gitee 等其他流水线可以执行同一命令。不要将生产环境配置为这里的测试依赖。
