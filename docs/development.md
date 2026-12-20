# 开发与测试

## 环境与源码运行

后端包的最低 Python 版本为 3.11。核心单测、静态检查和打包在 Python 3.11 与 3.13 上运行。部署镜像及平台完整集成以 Python 3.12 为基准。前端使用 Node 24 与 npm 11，依赖按锁文件安装。

~~~bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r backend/requirements-core.lock
python -m pip install -r backend/requirements-dev-core.txt
cd frontend
npm ci
cd ..
~~~

数据库检查点、LangGraph SDK、LangSmith 和 Milvus 客户端的依赖需要一起升级。当前锁文件通过上游 SDK 使用 `meteorjson`。升级旧开发环境时，请使用新的虚拟环境或从锁文件重建镜像，避免保留旧版 `orjson`。维护方对 [meteorjson](https://github.com/trailofbits/meteorjson) 的支持计划截至 2027 年 5 月 31 日，届时需复核上游 SDK 的迁移方案。更新依赖后应验证旧检查点续聊、模型用量、Milvus 检索和图谱重建。

使用独立开发配置，先按[部署指南](deployment.md)启动依赖，再运行 `dev.sh`。API 自动重载，前端热更新。Worker 修改后通过同一环境文件或显式接管参数执行 `restart-worker`。受管文件统一使用业务 MinIO，API 与 Worker 使用同一私有桶及专用应用账号。

## 后端检查

~~~bash
cd backend
python -m ruff check --config ruff.toml src tests/unit tests/core ../tools
python -m ruff format --check --config ruff.toml src tests/unit tests/core ../tools
python -m mypy --config-file pyproject.toml
python ../tools/check_architecture.py src/daip
python -m pytest tests/unit -q
~~~

CI 的 Foundation 在 Python 3.11 和 3.13 上执行全部 `tests/unit`，并校验源码发布选择、wheel 内容、全部迁移和许可；Platform 在 Python 3.12 上执行全部 `tests/core`、前端检查、真实 API E2E 和完整浏览器回归。两组检查共同构成门禁。

### 仓库门禁入口

GitHub Actions 和其他 Linux 流水线可以复用仓库内的命令。先安装上面列出的锁定依赖，再按阶段执行：

```bash
bash tools/verify-core.sh foundation
bash tools/verify-core.sh wheel /tmp/zhiheng-wheel
bash tools/verify-core.sh backend-integration
bash tools/verify-core.sh frontend
bash tools/verify-core.sh browser --base-url http://127.0.0.1:15191 \
  --source-url http://127.0.0.1:15192 --output /tmp/zhiheng-browser-results
```

后端集成阶段需要下文列出的独立测试服务，包括 Milvus。缺少必需环境变量时直接失败，测试跳过原因会单列。浏览器阶段要求已启动的构建站点和源码 fixture host，准备方式见下文。已安装 wheel 的真实 API E2E 还需按 `.github/workflows/core-platform.yml` 单独运行。

### Gitee 合并门禁

2026-11-24 使用 Gitee 公共 API 核对 `cyhja/zhiheng`，`main` 返回 `protected: false`，没有打开的合并请求可以核对检查状态。仓库中的 GitHub Actions 文件不会自行成为 Gitee 的合并保护。

1. 在 Gitee 为合并请求配置流水线，使用本节的仓库命令。基础验证与平台集成使用各自的依赖和测试服务。启用工作空间执行的发布另跑沙盒专项。
2. 先在测试分支确认流水线能上报失败和成功，记录实际的检查名称。配置 `main` 分支保护，将这些检查设为合并前必需。
3. 核对一次失败的合并请求会被阻止，通过检查后才能合并，并在发布记录中保留该合并请求及流水线结果。

## 前端检查

~~~bash
cd frontend
npm run test:core
npm run lint:core
npm run format:check
npm run typecheck
npm run build:platform
~~~

## 构建验证

后端使用标准 Python wheel；tools/check_core_wheel.py 核对轮子文件、迁移、独立入口及 MIT 许可元数据和文本；传入 --source-root backend/src 可逐个核对 Python 文件清单与内容，CI 默认启用该检查。重复本机构建前应清理 backend/build，避免 setuptools 缓存把已删除的代码重新打入安装包。backend 中的 LICENSE 与 THIRD_PARTY_NOTICES.md 必须与根目录逐字节一致，构建检查会拒绝漂移的副本。Docker 构建上下文只包含源码和运行所需配置，不包含真实环境文件、过程记录或本机数据。

## 后端集成测试

从 `backend/` 运行 `pytest tests/unit tests/core`。集成测试需显式提供独立的 `ZHIHENG_TEST_DATABASE_URL`、`ZHIHENG_TEST_REDIS_URL`，同时提供 `ZHIHENG_TEST_S3_ENDPOINT`、`ZHIHENG_TEST_S3_ACCESS_KEY`、`ZHIHENG_TEST_S3_SECRET_KEY`；涉及向量索引时还需 `ZHIHENG_TEST_MILVUS_URI`。这些地址应指向专用测试服务，MinIO 测试账号需能创建和删除隔离测试桶。

每个业务用例拥有独立 PostgreSQL 数据库、Redis 队列、凭据密钥和独立 MinIO 测试桶；清理按创建时登记的精确资源执行。`ZHIHENG_TEST_RESOURCE_LOG` 可记录资源意图、创建和删除，不记录连接秘密。

### 工作空间专项

基础工具与适配器测试不需要真实模型和沙盒：

```bash
python -m pytest tests/unit/test_workspace_tools.py tests/unit/test_sandbox_adapter.py tests/unit/test_workspace_file_reader.py -q
```

公共工作空间执行回归位于 `tests/core/integration/test_work_agent_execution.py`。问候和权限用例使用真实 API、ARQ、官方 LangChain/PostgreSQL checkpoint 与原生计量，模型端为测试专用 OpenAI 兼容 HTTP 服务。Office 制作与续写用例另需显式提供 `ZHIHENG_TEST_SANDBOX_URL`、`ZHIHENG_TEST_SANDBOX_API_KEY`、`ZHIHENG_TEST_SANDBOX_IMAGE`，否则跳过该用例。

```bash
python -m pytest tests/core/integration/test_work_agent_execution.py tests/core/integration/test_file_objects.py -q
python -m pytest tests/core/integration/test_workspace_sandbox.py -q
```

这些用例分别验证真实任务队列、模型子调用计量、CSV→Excel/Word 与 PDF 预览、跨轮文件快照、旧成果字节不可变、空工作文件、控制字符、代码执行权限，以及多个文件对象登记的回滚、丢提交回执与取消。沙盒底层另覆盖实际隔离、超时、依赖和清理。测试服务应独立配置，不能复用生产任务环境；镜像及管理服务配置见[工作空间执行环境](deployment/workspace-sandbox.md)。测试通过不表示真实云端模型已完成兼容性与任务质量验证。

### 并发压测

在上述独立测试依赖就绪后，从 `backend/` 运行：

```bash
ZHIHENG_LOAD_TEST=1 python -m pytest tests/core/test_concurrent_runs_load.py tests/core/test_assistant_staggered_load.py -q -s
```

用例启动无热重载的 HTTP 服务、Worker 和确定性的测试模型，在临时数据库创建 50 个账号。对话、工作空间和混合场景均按 5、10、25、50 用户递增。每档输出 JSON，包含请求接纳、SSE 首次离开排队、首次收到文本、完成及数据库连接获取耗时的 P95。SSE 状态耗时包含观测延迟，连接获取耗时包含连接建立与校验。

智能助手另测 20 人与 50 人错峰各两轮，验证回答、历史归属和实际并发。压测和 API 启动入口共用 15 秒 HTTP 空闲连接保留时间，为默认保留 5 秒空闲连接的 HTTPX 客户端留出调度余量。这项设置只影响两次请求之间的空闲连接，不改变模型空闲超时、生成总时限或正在传输的 SSE。不要用自动重试掩盖生成请求的提交失败。

## 可选的 schema 模板

设置 `ZHIHENG_TEST_SCHEMA_TEMPLATE=1` 可减少反复应用同一组迁移的成本。每个 pytest 进程创建一个仅含当前迁移和默认目录数据的模板，并禁止连接修改；普通 app 用例从该模板创建各自的新数据库，随后照常检查迁移版本、初始化账号。数据库中的测试数据不跨用例复用。

仅使用 `settings` 的迁移专项仍从空数据库开始，继续验证真实升级、降级及回填。模板本身和每例数据库都登记并精确清理。未设置该变量时保留原初始化流程。

本机资源有限时，可按测试模块分进程执行，释放 SDK 和连接缓存；每例超时与大型参数化模块的总时限应分别设置。中断后的补验保留原结果和尝试标记，不覆盖业务断言失败。统计按唯一测试 ID 对齐，不能把调用阶段通过视作整个中断会话已完成。

图谱并行专项包含连续三次构建，每次最多轮询 120 秒；其进程时限需覆盖完整三轮及资源清理，不能直接套用普通用例的 120 秒时限。延长测试外层时限不修改业务任务时限或跳过构建／计费断言。

长参数化模块建议进一步按最多25项切分为独立 pytest 进程，保留每批完整的退出状态、调用和清理结果。被内存上限中断的模块应整组复验；只有完整完成的模块才能在同一源码快照的续跑中复用。大文件参数使用简短用例标识，避免把二进制内容展开为数 MB 的节点名。

## Guide 目录与翻页

目录结构、旧链接映射和任务导航由 `frontend/tools/guide.py` 统一生成。正文仍保存在 `frontend/public/guide/` 各篇静态 HTML 中，编辑范围为文章标题至本章翻页之前。新增或合并页面时同步更新 `CHAPTERS` 和 `ALIASES`，保留外部书签引用的章节 ID。导航页 `intro/index.html` 和旧地址跳转页由脚本完全生成。

从仓库根目录执行以下命令，先生成，再检查导航是否一致、文档链接与资源是否存在。重新构建后，Web 镜像直接提供静态文件。

```bash
python frontend/tools/guide.py
python frontend/tools/guide.py --check
python frontend/tests/guide/check.py
```

浏览器检查使用本机独立的静态服务和 Chromium，验证六章的翻页顺序、旧链接、图文步骤、放大、复制和示例下载。无须启动业务实例。

## 图文教程截图

平台说明的 7 组教程位于 `frontend/public/guide/`。截图脚本读取前端构建产物，在本机临时启动只提供静态文件的预览服务，使用浏览器回归中的演示数据。无需业务登录、真实模型或服务商密钥。请在装有中文字体、Pillow 及 Python Playwright 的环境执行。

```bash
cd frontend
npm run build:platform
python -m playwright install chromium
python tests/guide/generate.py
python tests/guide/check.py
```

脚本在所有场景完成后更新 `public/guide/assets/tutorials/` 的标注图和示例资料，并同步文章中的图片尺寸和放大定位。发布前检查示例中没有真实账号、凭据或私有内容，再重新构建前端。仅修改文字时不需要重拍。

## 浏览器回归

`frontend/tests/browser/run_regressions.py` 发现所有 `*regressions.py` 中本地声明的测试方法，避免把继承来的同一用例重复计数。默认单进程串行执行；失败保留原始结果，不自动重试。

先在仓库根目录导出当前公开 API schema。该命令只执行 ASGI OpenAPI 端点，不启动应用服务，也不连接数据库或供应商。

```bash
export PLATFORM_SCHEMA_FIXTURES=/tmp/zhiheng-browser/schema
PYTHONPATH=backend/src python tools/export_openapi.py --output "$PLATFORM_SCHEMA_FIXTURES"
```

完成前端构建后，在 `frontend/` 的两个独立终端使用相同的 `PLATFORM_SCHEMA_FIXTURES`，分别启动构建站点与源码服务：

```bash
node node_modules/vite/bin/vite.js preview --config tests/browser/vite.config.ts --host 127.0.0.1 --port 15191 --strictPort
node node_modules/vite/bin/vite.js --config tests/browser/vite.config.ts --host 127.0.0.1 --port 15192 --strictPort
```

该测试配置固定让 `/api` 与 `/v1` 返回 404，并从导出目录提供两份公开 schema。保持两个服务运行，再从仓库根目录执行：

```bash
python frontend/tests/browser/run_regressions.py \
  --base-url http://127.0.0.1:15191 \
  --source-url http://127.0.0.1:15192 \
  --output /tmp/platform-browser-results
```

结束后停止两个终端中的服务。CI 使用相同入口，分别保留服务日志、schema、用例清单、JSONL 与截图；真实 API E2E 在单独的普通 preview 上先行执行，API 与 Worker 从已安装的 wheel 启动。

`--base-url` 使用当前前端构建的独立静态站点。站点的 `/api` 与 `/v1` 应返回 404，不能代理正常业务实例；用例自行提供受控 HTTP/SSE 响应。`--source-url` 是同一源码的 Vite 服务，只用于直接导入 `/src/` 的组件测试。静态站点还应提供 `/openapi/resources-v1.json` 与 `/openapi/inference-v1.json`。该层验证真实浏览器交互与接口边界，API、Worker、数据库及真实模型协议需要另做集成测试。

运行前设置 `PLATFORM_SCHEMA_FIXTURES` 为上述两份公开 schema 的目录，`PLATFORM_RESOURCE_SCREENSHOTS` 为可写截图目录。各模块可用自己的 `*_EVIDENCE` 环境变量设置截图目录。需要 Python Playwright 和 Chromium；Node 与前端依赖版本按 `frontend/package.json`。

## Windows 与局域网 HTTP

使用 Windows Python 安装的 Playwright，可通过 `--executable-path` 指定 Chrome 或 Edge。`--map-host lan-check.test` 仅给该测试浏览器添加 `lan-check.test → 127.0.0.1` 映射，不修改系统 DNS。配合 `--base-url http://lan-check.test:端口` 验证非安全上下文；必须另外核实 `window.isSecureContext === false`，不能打开“把不安全地址视为安全”的浏览器开关。

读取复制结果需要同一端口的可信 localhost 页面。runner 默认把 `CLIPBOARD_READ_ORIGIN` 设为 `--base-url`；局域网 HTTP 测试应显式设置 `PLATFORM_CLIPBOARD_READER_URL=http://127.0.0.1:端口/platform.html` 和 `CLIPBOARD_READ_ORIGIN=http://127.0.0.1:端口`。读取端验证浏览器的真实剪贴板，不给受测页面补造 `navigator.clipboard`。

浏览器内的 HTTP 探针使用页面的同源 fetch；Playwright 独立 APIRequestContext 不继承浏览器 DNS 映射。此方式验证浏览器限制，不代表实际另一台设备的网络、防火墙和路由也已通过。真实跨设备入口须单独检查。

## 结果与资源

- `manifest.json` 保存用例清单、站点和并发数；每个 worker 的 JSONL 保存结果、断言、页面异常、脚本 HTTP 错误、失败及未完成请求。
- `--tests-file` 接受用例 ID 的 JSON 数组，可做修复后的定向复核。复核应使用新输出目录，保留第一次失败证据。
- `--case-timeout` 可覆盖全部用例时限。默认每例 90 秒，明确声明的跨页面综合检查可使用单独时限（11 页刷新检查为 180 秒）；超时保留失败，不转为成功。
- `--workers` 默认 1。资源足够时可显式设为 2–4；共享剪贴板的用例应保持串行。
- 可选 `--host-memory-status` 接收外部监控的 JSON 文件，优先使用 `commit_limit`、`commit_bytes` 与 `available_phys_mb`；旧监控仅有 `commit_percent` 时仍兼容。剩余可提交内存不超过 1536 MiB（旧监控提交率达到 92%）或可用物理内存不超过 1500 MiB 时，下一用例等待；15 分钟仍无空间会明确中断，不跳过用例。

测试清单的通过数与真正执行的测试 ID 对齐。中断、跳过、环境失败和业务断言失败分别报告，不能用后续复核覆盖首次失败。

## 准备发布源码

使用 tools/export_source.py 从当前工作区导出源码快照，包含新增和已修改文件，排除删除文件、环境秘密、运行数据、历史过程记录、缓存和旧 Git 历史。

~~~bash
python tools/export_source.py --check
python tools/export_source.py --output /absolute/path/outside-project/zhiheng-ai-source.zip
~~~

新仓库需要从该快照重新初始化 Git，才能让已删除的旧源码和过程文档不进入新仓库历史。不要把旧仓库 .git 目录一起复制。运行数据库、向量、用户文件和部署密钥使用独立备份迁移，不通过源码包发布。
