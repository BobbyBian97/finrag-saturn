# FinRAG-Saturn

企业级金融检索增强生成（RAG）系统：金融级可信问答——引用溯源 · 拒答机制 · 私有化合规 · 评测体系。

设计依据：`docs/开发架构设计及功能设计书-企业级金融RAG.md`（FRS-RA-003）。
当前阶段：一期功能已点亮（F-01~F-11，里程碑 M1~M3）；评测（F-12）仍为二期占位（501）。

## 一期能力

| 功能 | 说明 |
| --- | --- |
| F-01/F-02 文档接入 | pdf/docx/html/xlsx/csv/txt/md（OFD 明确报错）；块级切片 + 句读边界 + 表格整体保留 |
| F-03 索引 | SQLite 持久化 + BM25（中文双字切分）+ numpy 余弦向量，支持增量/删除/全量重建 |
| F-04/F-05 检索 | BM25 + 向量双路召回，RRF 融合；可选外部重排（未启用时按融合序截断） |
| F-06/F-08 生成 | 定界资料提示词、[n] 引用对齐、三条件拒答；拒答不入引用 |
| F-07 会话 | 会话列表/追问/历史，历史注入生成上下文（条数可配） |
| F-09 语料管理 | 文档列表/状态/删除、解析质量报告、索引统计与重建 |
| F-10/F-11 安全 | 登录认证与会话、口令策略、三员分立、角色×部门×语料×分级前置过滤；全链路审计（登录/账号/业务事件） |

管理端全部业务端点（文档、索引、审计、评测、用户管理）只接受登录会话
（`Authorization: Bearer`），不再信任可伪造的 `X-FinRAG-User`；问答端一期仍以
`X-FinRAG-User` 标识（本地 users 表，dev 环境空库自动预置 admin，TQ-6 确认后升级 SSO）。
管理动作按三员角色隔离执行。

## 安装

```bash
python -m venv .venv
# pip 缓存默认落 C 盘（%LocalAppData%\pip\cache）；先重定向到数据盘再安装
export PIP_CACHE_DIR=/d/workspace/AI-RAGFinance/finrag-saturn/data/pip-cache   # PowerShell: $env:PIP_CACHE_DIR="D:\...\data\pip-cache"
.venv/Scripts/python.exe -m pip install -e ".[api,ui,dev]"   # Windows Git Bash
```

T1 中间件（PostgreSQL/Qdrant/Meilisearch/Valkey）连接模板见
`deploy/podman/env.example`，部署与 secrets 说明见 `deploy/podman/README.md`。

## 启动

```bash
# API 服务（健康检查 http://127.0.0.1:8000/healthz）
.venv/Scripts/python.exe -m uvicorn finrag_saturn.api.app:create_app --factory

# 问答端 / 管理端（Streamlit）
.venv/Scripts/python.exe -m streamlit run src/finrag_saturn/ui/qa_app.py
.venv/Scripts/python.exe -m streamlit run src/finrag_saturn/ui/admin_app.py
```

## 文件存储

管理端上传的文件经可切换存储中间层落盘，检索/问答链路不直接依赖存储后端。

### 默认 MinIO（对象存储）

1. 一次性安装依赖：`pip install -e ".[api,ui,dev,minio]"`（boto3 为可选 extra）。
2. `.env` 默认 `FINRAG_STORAGE_BACKEND=minio`；填写
   `FINRAG_STORAGE_ENDPOINT`（默认 `http://127.0.0.1:9000`，须为 `http(s)://host:port`）、
   `FINRAG_STORAGE_BUCKET`、`FINRAG_STORAGE_ACCESS_KEY`、`FINRAG_STORAGE_SECRET_KEY`。
   凭据缺失时启动报错，并提示可改用 `local`。
3. 重启 API（无需改代码）；访问 `GET /api/v1/storage/status` 确认
   `backend=minio, available=true`。
4. 常用可选变量：`FINRAG_STORAGE_REGION`、`FINRAG_STORAGE_PREFIX`、
   `FINRAG_STORAGE_USE_PATH_STYLE`、`FINRAG_STORAGE_VERIFY_TLS`、
   `FINRAG_STORAGE_AUTO_CREATE_BUCKET`、`FINRAG_STORAGE_TIMEOUT`（默认 5 秒）、
   `FINRAG_STORAGE_MAX_RETRIES`（默认 1）。
- 端点中不得包含 `user:pass@`；凭据只放在 ACCESS_KEY/SECRET_KEY。
- 桶应保持私有；MinIO 不可用时文件端点返回 502，问答/列表不受影响。

### 切换本地存储

- 在 `.env` 设置 `FINRAG_STORAGE_BACKEND=local` 后重启 API，无需安装 boto3、
  无需配置端点与凭据。
- 存储根为 `{FINRAG_DATA_DIR}/files`（默认 `data/files`），可用
  `FINRAG_STORAGE_LOCAL_ROOT` 改为 D 盘任意目录。
- 两种后端共用对象键规则：`finrag/<sha256 前两位>/<sha256>`，路径不含原始文件名；
  同内容同后端重复上传返回同一 `file_id`（`deduplicated=true`）。
- 上传：`POST /api/v1/files`（仅 sysadmin，multipart 字段 `file`）返回 `file_id`；
  接入：`POST /api/v1/documents` 使用 `file_id`（与服务器路径 `source_uri` 二选一）。
- 上传上限 `FINRAG_MAX_UPLOAD_BYTES`（默认 50 MiB）；服务端流式计数并计算 SHA-256。

### 临时目录与不写 C 盘

Python/Starlette 对超过 1MiB 的 multipart 分块会用 `SpooledTemporaryFile` 写入
进程 TEMP。`deploy/start-api.ps1`、`deploy/start-local.ps1` 会在启动前把
`TEMP`/`TMP`/`TMPDIR` 指向 `FINRAG_UPLOAD_TEMP_DIR`（未设置则
`<repo>/data/tmp`）并创建该目录；`data/run-api.bat` 固定指向仓库 `data/tmp`
（不读取该环境变量）。手动 `uvicorn` 启动时必须显式设置这三个变量到 D 盘或
其他数据盘，不得落到系统盘。

API 中间件会在 multipart 解析前按 `Content-Length` 直接 413 拒绝超限上传；
若请求没有 `Content-Length`（如 chunked），中间件无法预判，只能由应用层流式
计数兜底，此时框架可能已把分块 spool 到 TEMP。反向代理应设置
`client_max_body_size`（建议不低于 `FINRAG_MAX_UPLOAD_BYTES` + 5 MiB），
并尽量强制 `Content-Length`，降低该残余风险。

### 备份

- Local：按“先对象、后数据库”的顺序备份（先复制存储根，再备份 SQLite），
  避免数据库记录指向尚未备份的对象。
- MinIO：依赖服务端版本化/对象锁；桶保持私有，按最小权限授予
  PutObject/GetObject/DeleteObject（前缀 `FINRAG_STORAGE_PREFIX/*`）。
- 中间件（T1-4）：`deploy/backup/backup-middleware.sh`（WSL 内执行）将
  PostgreSQL/Qdrant/Meilisearch/Valkey 落到 `data/backups/t1/staging` 并生成
  manifest；`deploy/backup/encrypt-backups.ps1` 用 age 公钥加密全部产物、删除
  明文并记账到 `data/t1/backup-log.csv`；恢复演练入口为
  `deploy/backup/restore-drill.ps1`。加密链路、出机审批、密钥托管与恢复步骤
  详见 `deploy/backup/README.md`。
- 演练与冒烟（T1-6）：`deploy/t1-smoke.ps1`（17 项连通性冒烟）、
  `deploy/t1-resource.ps1`（四容器内存资源门 ≤1.0GB + vhdx 落盘位置）、
  `deploy/t1-power-drill.ps1 -Confirm`（受控 `wsl --shutdown` 断电自启演练，
  需人工确认后执行）。

## 异步文档接入（大文档）

`POST /api/v1/documents` 保持同步语义（兼容旧调用与测试），但内部改为经
`IngestRunner.run_sync` 入队：同步与异步请求共享同一单 worker 队列和同一在飞去重
表，同源异步解析在飞时再发同步请求会复用同一任务并等待其结果，不会重复 load；
同步请求可能排在已在飞的异步任务之后串行执行。同步端点最多等待
`FINRAG_INGEST_SYNC_TIMEOUT`（默认 900 秒）：超时返回 400 `IngestError`，后台
任务继续执行，可轮询文档状态。管理端与大批量接入请使用异步端点：

- `POST /api/v1/documents/async`：入参与鉴权同同步端点；登记 PENDING 文档后立即
  返回 `202 Accepted`（响应体为文档信息 + `deduplicated`），`Location` 指向
  `/api/v1/documents/{id}/status`。
- 状态机：`pending → parsing → indexing → indexed | failed`。轮询状态端点可看到
  当前阶段；失败时响应包含 `error_type` 与 `error`。
- 解析在 API 进程内的单个后台 daemon worker 中串行执行，避免并发抢占 CPU/内存。
  因此 **API 必须单进程运行**（uvicorn 不要开多个 worker，也不要起多个实例）；
  多进程会各自恢复 pending 文档，可能重复解析。同步端点同样跨进程无去重。
- 去重：同 `(corpus_id, source_uri)` 在飞期间重复提交返回同一 document_id 且
  `deduplicated=true`，不会重复解析；进入终态后重新提交沿用现有语义：
  document_id 不变、提交成功后版本 +1、替换旧切片。
- 重提的两阶段语义（`prepare` 单行 + attempt 快照）：
  - 重提只把旧文档置为 `pending`，不改旧行的标题、版本、分级与日期；旧 meta
    （含上一成功版本的解析产物 `text/blocks/page_count` 等）保留，本次基准
    版本/状态/标题记入内部 attempt 快照。解析期间不把 Loader 结果写回旧行，
    只有提交成功/失败时才落库，避免中断恢复后出现「旧切片 + 新标题」。
  - **解析+切片阶段失败**：恢复原状态（通常 `indexed`），版本、标题、旧切片
    与旧解析产物均不动，`error/error_type` 可查询，问答端仍能召回上一成功版本；
    同步调用返回 400。失败重提的 Loader 不会收到旧 `text/blocks` 等产物。
  - **提交阶段失败**（删旧切片→写新索引）：重提在删除旧切片前已快照旧版本；
    任一步失败会先清理可能半写入的新切片，再用快照恢复旧版本，文档回到
    `indexed` + 基准版本/标题并记录 `error`（需修正后重新提交）。仅当无法恢复
    （首次接入/旧版本无切片/行已删除）或恢复本身失败时置 `failed` 并清理切片。
    进程在提交中途崩溃仍走 interrupted→`failed` 清理，不自动恢复旧版本。
  - 标题优先级：本次显式 > 旧显式 > Loader/自动标题。重提不传标题时沿用旧显式
    标题；旧为自动标题则允许本次解析标题更新；本次显式标题仅在提交成功后生效。
- 失败与重启：「失败为终态」仅指**首次接入**（无上一成功版本）：需人工修正后
  重新提交，不会自动重试。重提解析失败会回滚到基准状态（`base_status`，通常
  `indexed`），`error/error_type` 可查，同样需要重新提交（不自动重试）。服务
  进程启动后**首个依赖容器的 API 请求**时执行一次恢复（进程内容器双检锁单例，
  冷启动并发请求只构建/恢复一次；无 lifespan 钩子）。恢复矩阵按 attempt 状态
  精确判定：
  - `pending`：重新入队，成功提交才版本 +1；
  - `parsing` 且存在 attempt 且 `attempt.status != committing`（重提，无论基准
    状态是 `indexed` 还是 `failed`）：恢复 `base_status` 与 `base_title`，记录
    “服务重启中断”，旧版本/切片/解析产物不变（不清理索引），
    `attempt.status=failed`；
  - `parsing` 且无 attempt（首次接入）：置 `failed`；
  - `indexing` 或 `attempt.status=committing`：置 `failed`，并 best-effort
    清理该文档可能已写入的切片与统计（failed 内容不可检索；旧切片可能已删）。
- 删除守卫：非终态（`pending/parsing/indexing`）文档删除返回 409
  `ConflictError`，需等待接入完成或失败后再删；`indexed` 但带 `error` 表示上次
  重提失败、上一成功版本仍在，可正常检索与删除。
- 管理端「文档接入」页提交后即显示“已提交，正在接入”，每 2 秒轮询状态并在终态
  展示结果或失败原因；在飞期间提交按钮禁用，服务端去重兜底。轮询保护：连续 5 次
  状态查询失败自动停止轮询并恢复提交按钮；可点“停止等待”只停页面轮询（后台任务
  继续）；超过 10 分钟仅提示耗时较长，不强制停止；终态 `indexed` 且带 `error`
  表示本次重提失败、上一成功版本仍在。

`deploy/start-api.ps1` 与 `deploy/start-local.ps1` 按 `FINRAG_UPLOAD_TEMP_DIR`
（未设置则仓库 `data/tmp`）设置 `TEMP`/`TMP`/`TMPDIR`；`data/run-api.bat` 固定
指向仓库 `data/tmp`；手动启动 API 时必须显式设置这三个变量，避免上传分块落到
C 盘。

## 切片策略与回滚

接入切片采用结构感知（标题/条款/TOC）+ token 预算 + 表格行组（每组重复标题/
表头/单位），并为每个 chunk 写入确定性上下文前缀所需元数据（anchor）。配置项见
`.env.example` 的 `FINRAG_CHUNK_*`：

- `FINRAG_CHUNK_CONTEXT_PREFIX_ENABLE=false`：运行期开关，BM25、embedding 与
  提示词来源行立即按“无前缀”处理，即使旧 chunk 的 anchor 记录了
  `context_version=1`。**已持久化的旧向量不会自动退回原文**：旧向量是带前缀
  文本的向量；若要求 embedding 也完全回退，必须重建向量（删除后重新接入，或
  执行全量索引重建）。
- `FINRAG_CHUNK_STRUCTURE_ENABLE=false`：只影响**新接入**的切片（不再生成新的
  section_path/clause）；存量 chunk 仍保留旧结构元数据，前缀开关打开时仍可能
  使用。若要求完全回滚，必须重切存量文档。
- `FINRAG_CHUNK_KEEP_TABLE_WHOLE=false`：表格退回旧窗口行为（应急回滚），
  不写表头/行区间定位字段。
- 接入前审计（P0-6）：切片完成后、删除旧切片之前校验表格数值多重集；数值缺失
  以 `ChunkAuditError` 失败并保留旧版本切片，表头缺失/章节覆盖不足只写入审计
  warning。审计摘要随成功文档写入 DOC_UPLOAD 审计与解析质量报告
  (`/api/v1/documents/quality` 的 `chunk_quality`)。
- 生成端预算（P0-5）：`FINRAG_MAX_CONTEXT_CHARS` 限制提示词资料总字符数；
  相邻同块窗口重叠只在提示词渲染时裁剪，引用仍对应原 chunk。
- 已索引的旧文档不会自动重切；同来源重新接入沿用 `version+1` 并替换该文档的
  全部切片。

## 管理端登录与账号运维

管理端启用登录门禁：未登录时不发起任何 API 请求；三员账号通过
`POST /api/v1/auth/login` 获取 Bearer 会话，页面导航与 API 权限双重限制。

### 首次启动与默认账号

1. 首次启动前设置 `FINRAG_ADMIN_PASSWORD`（须满足口令复杂度策略），仅用于为种子账号
   `admin` 写入初始密码；该账号首次登录会被强制改密。
2. 生产上线前应禁用或重命名默认 `admin`，改用 CLI 创建实名三员账号。
3. 创建账号（临时密码只打印一次，账号首次登录强制改密）：

```bash
.venv/Scripts/python.exe -m finrag_saturn.cli create-user zhangsan --role sysadmin --dept 信息科技部
.venv/Scripts/python.exe -m finrag_saturn.cli create-user lisi --role secadmin --dept 安全部
.venv/Scripts/python.exe -m finrag_saturn.cli create-user wangwu --role auditor --dept 审计部
.venv/Scripts/python.exe -m finrag_saturn.cli list-users
.venv/Scripts/python.exe -m finrag_saturn.cli audit-verify   # 校验审计哈希链
```

### 角色与权限

| 角色 | 中文 | 可见页面 | 主要权限 |
| --- | --- | --- | --- |
| `sysadmin` | 系统管理员 | 文档接入 / 语料管理 / 索引状态 / 评测看板 | 语料上传删除、索引重建、质量报告 |
| `secadmin` | 安全管理员 | 用户与安全 | 创建/改角色/禁用/启用/重置口令/解锁（不含系统管理员账号） |
| `auditor` | 安全审计员 | 审计检索 | 仅审计查看，不能管理系统或用户 |

安全管理员在「用户与安全」页创建账号或重置口令后，一次性临时密码只显示一次；
三权分立下不能操作自己的角色、禁用或重置自己，且系统保护最后一名安全管理员。
为防止安全管理员借创建账号或重置口令取得业务权限，`sysadmin` 账号只能由运维
通过本地 CLI 创建/设密，API 拒绝创建、提升或重置系统管理员。

### 会话与口令策略

- 会话绝对有效期 8 小时、空闲 30 分钟超时，每用户最多 3 个并发会话（登录裁剪最旧）。
- 连续 5 次登录失败锁定 30 分钟；成功登录清零；触发锁定时即时吊销该账号全部会话。
- 口令至少 12 位，包含大写/小写/数字/特殊字符中至少 3 类，不得包含用户名；
  90 天定期更换，最近 5 次口令不可复用。
- 首次登录、口令重置或过期后只签发改密专用短时令牌，改密成功吊销全部会话并要求重新登录。
- 审计事件按行写入 SHA-256 哈希链并维护链头锚点：并发写入使用 `BEGIN IMMEDIATE`
  串行化，`audit-verify` 可同时发现中途篡改与尾部截断；审计留存低于 180 天将拒绝启动。

### 退出

侧栏「退出登录」调用 `POST /api/v1/auth/logout` 吊销服务端会话（网络失败时仍清空本地
会话与健康缓存），随后回到登录页。会话过期、禁用、重置口令同样会立即失效。

部署到测评环境前，请按 `docs/等保三级部署与安全配置.md` 完成 TLS、数据目录 ACL、
审计保留 ≥180 天与默认账号处置。

## 链路监控（全链路追踪 / 指标 / 结构化日志）

开关为 `FINRAG_MONITORING_ENABLE`（默认开启）。关闭后中间件直接透传、span 为空操作，
除 `/api/v1/monitor/status` 外的监控端点返回 404。

| 端点 | 说明 |
| --- | --- |
| `GET /api/v1/monitor/status` | 开关、环境、采样率与保留链路数 |
| `GET /api/v1/monitor/traces?limit=50` | 最近链路列表（管理端“链路监控”页可视化） |
| `GET /api/v1/monitor/traces/{trace_id}` | 链路详情（阶段瀑布：开始偏移/耗时/状态/属性） |
| `GET /api/v1/monitor/metrics` | 指标 JSON（计数/仪表盘/延迟 P50/P95/P99） |
| `GET /metrics` | Prometheus 文本格式（无鉴权只读采集入口，已豁免限流） |

采集范围：HTTP 请求 → 鉴权 → BM25/向量/RRF → 重排 → LLM → 引用/拒答 → 会话 → 审计，
以及文档接入（加载/切片/索引）与索引重建。请求级链路 ID 通过 `X-Trace-Id` 响应头返回，
入站 `X-Trace-Id`/`X-Request-Id` 可跨网关透传；`X-FinRAG-Trace: 1` 可强制采样单次请求。

开发 / 生产差异（`FINRAG_ENV`）：

| 维度 | dev | prod |
| --- | --- | --- |
| 采样率（`SAMPLE_RATE=-1` 自动） | 1.0 | 0.2 |
| 日志格式（`LOG_FORMAT=auto`） | 文本单行 | JSON 单行（可加 `LOG_FILE` 落文件） |
| 监控端点权限 | 本机开放 | 仅 sysadmin / admin / auditor（Bearer 会话） |

`GET /metrics` 两个环境均无鉴权：只输出计数/耗时分位/状态码等聚合值，绝不包含
问题/答案正文、用户标识或密钥；Prometheus 从 WSL 回环采集，接入步骤见
`deploy/monitoring/README.md`（Prometheus + Grafana + Loki + Promtail）。

全环境均不记录问题/答案正文，只记录结构与耗时；数据保留在进程内环形缓冲
（`MONITORING_MAX_TRACES`），重启即清空，生产长期留存请接 `/metrics` 与日志文件。

## 测试与检查

```bash
.venv/Scripts/python.exe -m pytest
.venv/Scripts/python.exe -m ruff check .
```

## 分层规则（FRS-RA-003 3.2）

`ui/` `api/` → `services/` → `core/` → `types/config/exceptions`；`adapters/` 实现 `core/` 的 Protocol。
`core/` 禁止依赖 fastapi/streamlit/pydantic 及 `api/`、`ui/`、`adapters/`（tests/test_layering.py 断言）。

## 文档

| 编号 | 文档 |
| --- | --- |
| FRS-RA-001 | docs/需求调研书-企业级金融RAG.md |
| FRS-RA-002 | docs/业务需求图-企业级金融RAG.md（.drawio 为图形主源） |
| FRS-RA-003 | docs/开发架构设计及功能设计书-企业级金融RAG.md |
