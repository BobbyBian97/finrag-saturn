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
| F-10/F-11 安全 | 角色×部门×语料×分级前置过滤；全链路审计（含 AUTH_DENY/AUDIT_VIEW） |

一期身份传递为 `X-FinRAG-User` 请求头（本地 users 表；dev 环境空库自动预置 admin），
TQ-6 确认后升级 SSO。管理动作（上传/删除/重建/审计查看）仅 admin/auditor 可执行。

## 安装

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -e ".[api,ui,dev]"   # Windows Git Bash
```

## 启动

```bash
# API 服务（健康检查 http://127.0.0.1:8000/healthz）
.venv/Scripts/python.exe -m uvicorn finrag_saturn.api.app:create_app --factory

# 问答端 / 管理端（Streamlit）
.venv/Scripts/python.exe -m streamlit run src/finrag_saturn/ui/qa_app.py
.venv/Scripts/python.exe -m streamlit run src/finrag_saturn/ui/admin_app.py
```

## 链路监控（全链路追踪 / 指标 / 结构化日志）

开关为 `FINRAG_MONITORING_ENABLE`（默认开启）。关闭后中间件直接透传、span 为空操作，
除 `/api/v1/monitor/status` 外的监控端点返回 404。

| 端点 | 说明 |
| --- | --- |
| `GET /api/v1/monitor/status` | 开关、环境、采样率与保留链路数 |
| `GET /api/v1/monitor/traces?limit=50` | 最近链路列表（管理端“链路监控”页可视化） |
| `GET /api/v1/monitor/traces/{trace_id}` | 链路详情（阶段瀑布：开始偏移/耗时/状态/属性） |
| `GET /api/v1/monitor/metrics` | 指标 JSON（计数/仪表盘/延迟 P50/P95/P99） |
| `GET /metrics` | Prometheus 文本格式（生产采集入口） |

采集范围：HTTP 请求 → 鉴权 → BM25/向量/RRF → 重排 → LLM → 引用/拒答 → 会话 → 审计，
以及文档接入（加载/切片/索引）与索引重建。请求级链路 ID 通过 `X-Trace-Id` 响应头返回，
入站 `X-Trace-Id`/`X-Request-Id` 可跨网关透传；`X-FinRAG-Trace: 1` 可强制采样单次请求。

开发 / 生产差异（`FINRAG_ENV`）：

| 维度 | dev | prod |
| --- | --- | --- |
| 采样率（`SAMPLE_RATE=-1` 自动） | 1.0 | 0.2 |
| 日志格式（`LOG_FORMAT=auto`） | 文本单行 | JSON 单行（可加 `LOG_FILE` 落文件） |
| 监控端点权限 | 本机开放 | 仅 admin / auditor |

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
