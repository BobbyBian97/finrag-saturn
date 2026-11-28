<p align="center">
  <img src="assets/brand/saturn-app-icon-128.png" width="92" alt="FinRAG-Saturn 土星环图标">
</p>

<h1 align="center">FinRAG-Saturn</h1>

<p align="center">
  <strong>金融 RAG 问答引擎</strong><br>
  让每一个金融答案，都能回到原文的那一行。
</p>

<p align="center"><sub>FINANCE · RETRIEVAL · ANSWERS</sub></p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="Streamlit" src="https://img.shields.io/badge/UI-Streamlit-FF4B4B?logo=streamlit&logoColor=white">
  <a href="https://github.com/BobbyBian97/finrag-saturn/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/BobbyBian97/finrag-saturn/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="License" src="https://img.shields.io/badge/License-Apache_2.0-blue.svg">
</p>

<p align="center">
  <strong>简体中文</strong> · <a href="README.en.md">English</a>
</p>

---

**FinRAG-Saturn** 是面向财报、研报、公告与监管文件的检索增强生成（RAG）系统。它把「引用溯源、无据拒答、私有化合规、全链路可观测」做成系统能力，而不是提示词里的软约束：每个结论都能回到原文的页码与片段，检索不到依据时明确拒答，账号、审计、模型与存储全部可在内网闭环。

> **为什么叫 Saturn？** 土星的行星环，是一层层环绕核心的语料；多级检索像轨道，把答案精确送回它出发的那一行原文。

## 目录

- [界面预览](#界面预览)
- [核心能力](#核心能力)
- [系统架构](#系统架构)
- [快速开始](#快速开始)
- [默认用户与权限](#默认用户与权限)
- [使用指南](#使用指南)
- [配置说明](#配置说明)
- [部署与运维](#部署与运维)
- [路线图](#路线图)
- [项目结构](#项目结构)
- [开发与测试](#开发与测试)
- [文档](#文档)
- [安全说明](#安全说明)
- [License](#license)

## 界面预览

### 问答端 · 引用溯源与拒答

回答中的 `[1]`、`[2]` 与引用卡片一一对应，可展开原文片段并按需加载完整切片；语料没有依据时显示「未生成回答」，并给出原因与下一步建议。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/qa-citations-dark.png">
    <img src="assets/screenshots/qa-citations-light.png" alt="问答端：回答带 [n] 引用，无依据时明确拒答" width="100%">
  </picture>
</p>

| 问答端 · 开始提问 | 管理端 · 文档接入 |
| :---: | :---: |
| <picture><source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/qa-home-dark.png"><img src="assets/screenshots/qa-home-light.png" alt="问答端首页：会话侧栏与推荐问题" width="100%"></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/admin-ingest-dark.png"><img src="assets/screenshots/admin-ingest-light.png" alt="管理端：文档接入、语料库与数据分级" width="100%"></picture> |

### 管理端 · 链路监控

每个问答请求从 HTTP 入口、鉴权、BM25/向量召回、RRF、重排到生成与引用，逐阶段可回放；只记录结构与耗时，不记录问题与答案正文。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/admin-monitor-dark.png">
    <img src="assets/screenshots/admin-monitor-light.png" alt="管理端：问答全链路监控与阶段瀑布" width="100%">
  </picture>
</p>

## 核心能力

| 模块 | 能力 |
| --- | --- |
| **文档接入** | PDF / DOCX / HTML / XLSX / CSV / TXT / MD；OFD 明确报错。大文档异步接入，状态机 `pending → parsing → indexing → indexed / failed`，同源任务在飞去重。 |
| **切片与索引** | 结构感知切片（标题 / 条款 / TOC）+ token 预算；表格整体保留、超长按行组切分并重复表头；确定性上下文前缀。支持增量、删除与全量重建。 |
| **混合检索** | BM25（中文双字切分）+ 向量双路召回，RRF 融合；可选外部重排（如 bge-reranker）。按角色 × 部门 × 语料 × 数据分级（public / internal / sensitive）前置过滤。 |
| **可信生成** | 定界资料提示词、`[n]` 引用对齐、三条件拒答（无召回 / 低分 / 生成端判定无依据）、流式输出、AI 免责声明。拒答内容不进入引用。 |
| **会话管理** | 多会话、追问、历史注入（条数可配）、会话删除；历史与引用随会话持久化。 |
| **语料治理** | 文档列表 / 状态 / 删除、解析质量报告、切片审计（前 20 条）、索引统计与重建；非终态文档删除返回 409。 |
| **安全合规** | 登录会话、口令策略、三员分立、TOTP 双因素（可选）、登录锁定、接口限流；审计事件按 SHA-256 哈希链落库，可检测中途篡改与尾部截断。 |
| **全链路可观测** | HTTP → 鉴权 → 召回 → 重排 → 生成 → 引用 / 拒答 → 会话 → 审计的阶段追踪；`/metrics` 暴露 Prometheus 指标，可接 Grafana / Loki。 |
| **可切换基础设施** | SQLite / PostgreSQL；本地向量索引 / Qdrant + Meilisearch；本地队列 / Valkey + arq；本地文件存储 / MinIO。 |

## 系统架构

- **分层单向依赖**：`ui/`、`api/` → `services/` → `core/` → `types/config/exceptions`；`adapters/` 实现 `core/` 定义的 Protocol。`core/` 禁止依赖 FastAPI / Streamlit / Pydantic，由测试固化。
- **问答主链路**：鉴权与限流 → 权限过滤 → BM25 + 向量双路召回 → RRF 融合 → 可选重排 → 定界提示词 → LLM 流式生成 → `[n]` 引用对齐 / 拒答 → 会话落库 → 审计哈希链。
- **双端分工**：问答端负责「对话与溯源」，管理端负责「语料、索引、用户、审计与观测」；管理端服务于问答端。

<details>
<summary><b>展开总体架构图（FRS-RA-003）</b></summary>
<p align="center">
  <img src="docs/架构图-企业级金融RAG-总体架构.png" alt="FinRAG-Saturn 总体架构图" width="100%">
</p>
</details>

## 快速开始

### 环境要求

- Python **3.10+**
- 一个 OpenAI 兼容的 LLM 端点（本机 Ollama、Xinference、内网网关或云端 API 均可）
- 生产部署：WSL2 Ubuntu-22.04 + rootful Podman 4.6.2（Quadlet），Windows 侧保留原生 Ollama

本地体验最低配只需 SQLite + 本地文件存储，无需任何容器；生产栈为
**17 个 Podman 容器**（中间件/应用/边缘/隧道/监控），完整清单与端口见
[`deploy/podman/INVENTORY.md`](deploy/podman/INVENTORY.md)，
安装运维见 [`deploy/podman/README.md`](deploy/podman/README.md)。

### 1. 克隆与安装

```bash
git clone https://github.com/BobbyBian97/finrag-saturn.git
cd finrag-saturn

python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
                                   # Windows Git Bash:  source .venv/Scripts/activate
pip install -e ".[api,ui,dev]"
```

需要 PostgreSQL、分布式索引、arq 队列或 MinIO 时，再追加对应 extra：`.[pg]`、`.[search]`、`.[queue]`、`.[minio]`。

### 2. 配置 `.env`

```bash
cp .env.example .env
```

本地体验可直接用仓库根 `.env`；**生产容器栈**以仓库同级的
`finrag-saturn-local/config/.env` 为唯一配置源（`FINRAG_LOCAL_DIR` 可覆盖，
密钥/数据/日志/语料也集中在 `finrag-saturn-local`，不入 git），由
`deploy/podman/install-app.sh` 生成容器内 `/etc/finrag/app.env`。

最小可运行配置（本机 Ollama + 本地文件存储）如下；其余项保持默认即可：

```dotenv
FINRAG_ENV=dev
FINRAG_DATA_DIR=data

# --- LLM / Embedding（OpenAI 兼容端点）---
FINRAG_BASE_URL=http://127.0.0.1:11434/v1
FINRAG_API_KEY=ollama
FINRAG_CHAT_MODEL=qwen2.5:7b

FINRAG_EMBEDDING_ENABLE=true
FINRAG_EMBEDDING_MODEL=bge-m3
FINRAG_EMBEDDING_DIM=1024

# --- 快速开始不启用 MinIO，改用本地文件存储 ---
FINRAG_STORAGE_BACKEND=local

# --- 首次启动引导 admin 口令（仅首次生效，登录后强制改密）---
FINRAG_ADMIN_PASSWORD=ChangeMe_Strong-2026!
```

> [!NOTE]
> - 使用 OpenAI Embedding 时，设 `FINRAG_EMBEDDING_MODEL=text-embedding-3-small`、`FINRAG_EMBEDDING_DIM=1536`。
> - 也可以 `FINRAG_EMBEDDING_ENABLE=false` 仅用 BM25 跑通；此时向量召回与分数拒答不参与判定。
> - 切换 Embedding 模型或维度后必须重新接入 / 全量重建索引，混维会导致检索失败。
> - 生产演示使用 8K 上下文的 `qwen2.5-8k`：
>   `ollama create qwen2.5-8k -f deploy/ollama/Modelfile-qwen8k`，
>   并在 `local/config/.env` 设 `FINRAG_CHAT_MODEL=qwen2.5-8k`。
> - 完整配置见 [`.env.example`](.env.example)。

### 3. 启动 API（单进程）

```bash
python -m uvicorn finrag_saturn.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

健康检查：<http://127.0.0.1:8000/healthz>

> [!IMPORTANT]
> API 必须**单进程**运行（不要开多个 uvicorn worker，也不要起多个实例）。默认 `local` 队列下，文档解析与索引由 API 进程内的单 worker 串行执行；多进程会重复恢复 `pending` 文档、重复解析。

### 4. 启动前端

```bash
# 终端 2：问答端 → http://127.0.0.1:8501
python -m streamlit run src/finrag_saturn/ui/qa_app.py --server.port 8501

# 终端 3：管理端 → http://127.0.0.1:8502
python -m streamlit run src/finrag_saturn/ui/admin_app.py --server.port 8502
```

前端默认访问 `http://127.0.0.1:8000` 的 API；如 API 端口不同，设置 `FINRAG_API_BASE_URL`。

### 5. 首次登录

1. 打开管理端，用 `admin` + `FINRAG_ADMIN_PASSWORD` 登录，按提示设置新口令。
2. 在「文档接入」上传第一份财报或研报。
3. 创建问答端账号（问答端只接受 `analyst` / `guest` 角色）：

```bash
python -m finrag_saturn.cli create-user alice --role analyst --dept 研究部
```

一次性临时密码只打印一次，账号首次登录强制改密。随后即可在问答端用 `alice` 登录提问。

## 默认用户与权限

### 全新部署的引导账号

| 用户名 | 角色 | 初始口令 | 说明 |
| --- | --- | --- | --- |
| `admin` | `sysadmin`（系统管理员） | `FINRAG_ADMIN_PASSWORD` 的值 | `FINRAG_ENV=dev` 空库自动创建；仅首次启动写入，登录后强制改密。`prod` 不自动创建账号，请用 CLI。 |

### 本地演示环境的三员账号

以下为项目演示环境（`data/finrag.db` / 演示 PostgreSQL）中的预置账号，便于对照截图与体验三权分立：

| 用户名 | 角色 | 演示口令 | 可访问页面 |
| --- | --- | --- | --- |
| `admin` | `sysadmin` 系统管理员 | `FinRAG@Demo-2026-Sys` | 文档接入 / 语料管理 / 索引状态 / 评测看板 / 链路监控 / 双因素认证 |
| `secadmin` | `secadmin` 安全管理员 | `FinRAG@Demo-2026-Sec` | 用户与安全 |
| `auditor` | `auditor` 安全审计员 | `FinRAG@Demo-2026-Aud` | 审计检索 |

这些账号只存在于项目演示环境（`data/` 不入仓库），克隆仓库后不会自带；全新部署请按上一节创建账号。

> [!WARNING]
> 以上口令仅用于**本地演示**。README 公开后应视为已泄露：任何可被他人访问的部署都必须先轮换或禁用这些账号。生产环境请用 CLI 创建实名三员账号，并禁用或重命名默认 `admin`。

### 角色与登录边界

| 端 | 接受的角色 | 说明 |
| --- | --- | --- |
| 问答端 `8501` | `analyst`（分析师）、`guest`（访客） | 只做问答与查看被授权的语料，不能进入管理端。 |
| 管理端 `8502` | `sysadmin`、`secadmin`、`auditor` | 三员分立：系统管理、安全管理和审计互不越权。 |

- `sysadmin` / `secadmin` / `auditor` 账号只能由运维通过本地 CLI 创建 / 设密；管理端 API 的安全管理员只能管理 `analyst` / `guest` 业务账号，不能创建、改密或禁用特权角色，防止其借账号操作取得审计或语料权限。
- `secadmin` 不能操作自己的角色、禁用或重置自己；CLI 侧同样保护最后一名启用的安全管理员与系统管理员。
- 登录连续失败 5 次锁定 30 分钟；会话绝对有效期 8 小时、空闲 30 分钟；口令至少 12 位、四类字符取三类、90 天更换、最近 5 次不可复用。

常用账号运维命令：

```bash
python -m finrag_saturn.cli create-user <username> --role <sysadmin|secadmin|auditor|analyst|guest> [--dept 部门]
python -m finrag_saturn.cli set-password <username>
python -m finrag_saturn.cli disable-user <username>
python -m finrag_saturn.cli list-users
python -m finrag_saturn.cli audit-verify      # 校验审计哈希链（含尾部截断）
```

## 使用指南

### 管理端：接入第一份语料

1. 用 `sysadmin` 登录管理端，进入「文档接入」。
2. 上传文件或填写 API 服务器上的本地路径；指定语料库 ID、标题与数据分级。
3. 提交后立即返回，解析与索引在后台执行；页面每 2 秒轮询状态，失败会显示错误类型与原因。
4. 进入「语料管理」查看文档状态、失败原因、解析质量报告与切片审计，并可删除文档；进入「索引状态」查看切片统计、重建索引。

接入规则：

- 支持 PDF / DOCX / HTML / XLSX / CSV / TXT / MD，OFD 会明确报错；单文件上限 50 MiB（`FINRAG_MAX_UPLOAD_BYTES`），非上传请求体上限 1 MiB（`FINRAG_MAX_REQUEST_BYTES`，认证前强制）。
- 同一 `(corpus_id, source_uri)` 重新接入会沿用文档 ID、版本 +1，并替换旧切片。
- 解析与切片失败会保留上一成功版本，问答端仍可召回旧内容；提交阶段失败会回滚到基准版本。
- 非终态（`pending / parsing / indexing`）文档不能删除，需等待接入结束。

### 问答端：提问与溯源

1. 用 `analyst` / `guest` 登录问答端，新建会话。
2. 输入问题，例如「比较近三年营业收入与毛利率的变化」。
3. 回答中的 `[n]` 对应下方引用卡片；展开「原文片段」可核对页码、章节，并点击「加载完整原文」拉取该切片的完整上下文。
4. 语料无依据时显示「未生成回答」：给出拒答原因（未检索到可用依据 / 分数低于阈值 / 生成端判定无依据）与下一步建议。
5. 会话支持追问、切换与删除；历史消息按配置条数注入生成上下文。

### 三员操作边界

- **系统管理员**：文档接入、语料管理、索引重建、质量报告、链路监控、TOTP 绑定。
- **安全管理员**：创建 / 禁用 / 启用业务账号（`analyst` / `guest`）、改角色、重置口令、解锁；`sysadmin` / `secadmin` / `auditor` 账号由运维 CLI 管理。
- **安全审计员**：只读审计检索，不能管理系统或用户。

### 链路监控

管理端「链路监控」页可查看最近链路与阶段瀑布。HTTP 响应头 `X-Trace-Id` 返回请求级链路 ID；入站 `X-Trace-Id` / `X-Request-Id` 可跨网关透传。聚合指标见 `GET /metrics`（Prometheus 文本格式，无鉴权、仅聚合值，不含问题 / 答案正文）。

## 配置说明

完整变量见 [`.env.example`](.env.example)。常用配置分组：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `FINRAG_ENV` | `dev` | `dev` 允许联调回退；`prod` 强制 Bearer / 登录 Cookie 鉴权，关闭 `/docs` 与 `/openapi.json`。 |
| `FINRAG_DATA_DIR` / `FINRAG_DB_PATH` | `data` / `data/finrag.db` | 本地开发的数据目录与 SQLite 路径（`data/` 已 gitignore）；生产容器内由安装脚本重写为 `/app/data`，宿主机运行时文件在 `finrag-saturn-local/data`。 |
| `FINRAG_BASE_URL` / `FINRAG_API_KEY` / `FINRAG_CHAT_MODEL` | OpenAI / 空 / `gpt-4o-mini` | OpenAI 兼容 LLM 端点。 |
| `FINRAG_EMBEDDING_ENABLE` / `_MODEL` / `_DIM` | `true` / `bge-m3` / `1024` | 向量召回；关闭后仅 BM25。 |
| `FINRAG_RERANK_ENABLE` / `_MODEL` / `_BASE_URL` | `false` / 空 / 空 | 可选重排；留空端点复用 `FINRAG_BASE_URL`。 |
| `FINRAG_TOP_K` / `FINRAG_CANDIDATE_K` / `FINRAG_RRF_K` | `5` / `30` / `60` | 最终条数、召回候选数与 RRF 参数。 |
| `FINRAG_REFUSAL_MIN_SCORE` | `0.0` | 原始检索分拒答阈值；生产应按评测标定，`<=0` 表示不做分数拒答。 |
| `FINRAG_MAX_CONTEXT_CHARS` | `8000` | 提示词资料总字符预算。 |
| `FINRAG_STORAGE_BACKEND` | `minio` | `minio`（需 `.[minio]`）或 `local`；`local` 无需 boto3 与端点。 |
| `FINRAG_STORE_BACKEND` | `sqlite` | `sqlite` 或 `postgres`（需 `.[pg]` 与 Alembic）。 |
| `FINRAG_INDEX_BACKEND` | `local` | `local` 或 `distributed`（Qdrant + Meilisearch，需 `.[search]`）。 |
| `FINRAG_QUEUE_BACKEND` | `local` | `local` 为进程内单 worker；`arq` 使用 Valkey 持久队列（需 `.[queue]`）。 |
| `FINRAG_ADMIN_PASSWORD` | 空 | 仅首次为 `admin` 设密；生产建议改用 CLI。 |
| `FINRAG_AUDIT_RETENTION_DAYS` | `180` | 审计保留天数，等保三级要求 ≥180，禁止调低。 |
| `FINRAG_TOTP_ENABLE` | `false` | TOTP 双因素；仅 `sysadmin` / `secadmin` 可绑定。 |
| `FINRAG_MONITORING_ENABLE` | `true` | 全链路追踪开关。 |
| `FINRAG_API_BASE_URL` | `http://127.0.0.1:8000` | 前端访问的 API 地址。 |

> [!TIP]
> 环境变量加载顺序：真实环境变量 > `FINRAG_ENV_FILE` 指定文件 > 当前工作目录 `.env` > 默认值。手工启动时建议在仓库根目录执行，确保读到 `.env`。

## 部署与运维

### 生产部署（容器栈）

生产运行面全部由 WSL2 Ubuntu-22.04 内的 rootful Podman + systemd Quadlet
管理（**17 个容器**：中间件 5、存储/桥 2、应用 4、边缘 2、监控 4）。
Windows 侧只保留**原生 Ollama**（`127.0.0.1:11434`）、portproxy/防火墙与
一个最高权限登录任务；完整镜像/卷/网络/secret/端口表见
[`deploy/podman/INVENTORY.md`](deploy/podman/INVENTORY.md)。

| 入口 | 地址 | 链路 |
| --- | --- | --- |
| 公网问答端 | `https://finrag.ai-bong.cn` | 腾讯云 nginx（TLS）→ 反向 SSH 隧道 → `finrag-tunnel` → `finrag-caddy:8088` → `finrag-qa:8501` |
| 局域网管理端 | `http://<局域网IP>:8089` | Windows portproxy → WSL `finrag-caddy:8089` → `finrag-admin:8502` |
| API（本机） | `http://127.0.0.1:8010` | `finrag-api` 回环发布（运维/健康检查/备份） |
| 监控 | `http://127.0.0.1:3000` | Grafana；Prometheus 9090、Loki 3100 仅回环 |

```bash
# WSL 内 root，仓库根目录（幂等）：
bash deploy/podman/install-all.sh

# Windows 管理员一次性（登记登录自启任务；WSL 发行版按用户注册，不用 SYSTEM 任务）：
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install-autostart.ps1

# 日常健康检查：
bash deploy/healthcheck.sh
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\healthcheck.ps1
```

- API 保持单进程（容器即一个 uvicorn 实例）；大文档走异步端点
  `POST /api/v1/documents/async`，管理端轮询状态。
- 运行时配置/密钥/数据/日志/语料集中在同级 `finrag-saturn-local`（不入 git）；
  容器内端点由安装脚本改写为容器 DNS，密钥原值带入、从不轮换。
- 监控栈见 [`deploy/monitoring/README.md`](deploy/monitoring/README.md)；
  备份遵循「先对象、后数据库」：[`deploy/backup/README.md`](deploy/backup/README.md)；
  边缘与隧道见 [`deploy/caddy/README.md`](deploy/caddy/README.md)。
- 等保三级要求的 TLS、数据目录 ACL、审计留存、默认账号处置见
  [`docs/等保三级部署与安全配置.md`](docs/等保三级部署与安全配置.md)。

### 运维速查

```bash
python -m pytest                    # 单元 + 端到端 + 分层约束
python -m ruff check .              # 静态检查
python -m finrag_saturn.cli audit-verify   # 审计链完整性

# 容器栈（WSL root）：
podman ps --filter name=finrag- --format '{{.Names}} {{.Status}}'
systemctl status finrag-* --no-pager
podman logs -f finrag-api
```

监控端点：

| 端点 | 说明 |
| --- | --- |
| `GET /api/v1/monitor/status` | 开关、环境、采样率、保留链路数 |
| `GET /api/v1/monitor/traces?limit=50` | 最近链路列表 |
| `GET /api/v1/monitor/traces/{trace_id}` | 链路详情（阶段瀑布） |
| `GET /api/v1/monitor/metrics` | 指标 JSON（计数 / 仪表盘 / P50 / P95 / P99） |
| `GET /metrics` | Prometheus 文本格式（只读、豁免限流） |

## 路线图

- 一期已交付 F-01 ~ F-11：文档接入、索引、混合检索、受控生成、会话、语料治理、安全与审计。
- F-12 评测已提供最小闭环：`POST /api/v1/eval/runs` 支持检索/完整问答两种离线运行，管理端「评测看板」可运行并查看真实指标；标注集管理、历史趋势对比为后续迭代。
- SSO 仍未接入（`FINRAG_AUTH_MODE=sso` 会启动即报错，不再静默回退 local）；TOTP 双因素已实现、默认关闭。

## 项目结构

```text
finrag-saturn/
├─ src/finrag_saturn/
│  ├─ ui/              # Streamlit 问答端 / 管理端、品牌主题、会话门禁
│  ├─ api/             # FastAPI 路由、鉴权、限流、安全与监控中间件
│  ├─ services/        # 问答、接入、语料、会话、用户、评测服务
│  ├─ core/            # 与框架无关的领域核心：切片、检索、生成、拒答、安全、审计
│  ├─ adapters/        # OpenAI 兼容模型、解析器、SQLite/PG、Qdrant/Meilisearch、MinIO
│  └─ observability/   # 链路追踪、指标、结构化日志
├─ tests/              # 单元 / 端到端 / 分层约束测试
├─ deploy/             # container/(镜像) podman/(Quadlet) caddy/ monitoring/ backup/ network/
├─ docs/               # 需求、架构、等保、设计规格、部署拓扑
└─ assets/             # 品牌资产与应用截图

finrag-saturn-local/   # 同级目录，不入 git：config/ secrets/ data/ logs/ corpus/ backups/ tools/
```

## 开发与测试

```bash
python -m pytest
python -m ruff check .
```

分层规则由 `tests/test_layering.py` 断言：`ui/`、`api/` → `services/` → `core/` → `types/config/exceptions`；`core/` 不得导入 FastAPI / Streamlit / Pydantic，也不得依赖 `api/`、`ui/`、`adapters/`。

## 文档

| 编号 | 文档 |
| --- | --- |
| FRS-RA-001 | [需求调研书](docs/需求调研书-企业级金融RAG.md) |
| FRS-RA-002 | [业务需求图](docs/业务需求图-企业级金融RAG.md)（`.drawio` 为图形主源） |
| FRS-RA-003 | [开发架构设计及功能设计书](docs/开发架构设计及功能设计书-企业级金融RAG.md) |
| — | [等保三级部署与安全配置](docs/等保三级部署与安全配置.md) |
| — | [深空金环设计规格书](docs/设计规格书-深空金环.md) |
| — | [CI 说明](docs/ci.md) |
| — | [容器化部署（Podman）](deploy/podman/README.md) · [容器清单](deploy/podman/INVENTORY.md) · [监控栈](deploy/monitoring/README.md) · [备份与恢复](deploy/backup/README.md) · [Caddy 边缘](deploy/caddy/README.md) |

## 安全说明

- 仓库不包含 `.env`、数据库或生产凭据；`data/` 与 `.env` 已 gitignore。
- README 中的三员演示口令仅用于本地体验，公开即视为泄露；任何对外部署必须先轮换。
- 生产上线前请完成：禁用默认 `admin`、创建实名三员账号、启用 TLS、收紧数据目录 ACL、确认审计留存 ≥180 天、按评测标定 `FINRAG_REFUSAL_MIN_SCORE`。
- 全环境默认不记录问题 / 答案正文；监控只保留结构与耗时。链路数据在进程内环形缓冲，重启即清空，长期留存请接 `/metrics` 与日志文件。

## License

**Apache License 2.0** — 可自由使用、修改与分发，需保留版权与许可声明。详见 [LICENSE](LICENSE)。
