# 企业级金融 RAG 系统开发架构设计及功能设计书

| 文档属性 | 内容 |
| --- | --- |
| 项目名称 | FinRAG-Saturn 企业级金融检索增强生成系统 |
| 文档编号 | FRS-RA-003 |
| 文档版本 | v0.3 |
| 编写日期 | 2026-11-12 |
| 上游文档 | 《需求调研书-企业级金融RAG》（FRS-RA-001）、《业务需求图-企业级金融RAG》（FRS-RA-002） |
| 工程基线 | 本文第 12 章目录结构已在 `feature/develop-01` 分支落地：一期 F-01~F-11（M1~M3）功能点亮 |
| 图形文件 | `docs/架构图-企业级金融RAG.drawio`（双页主源：总体架构 + 问答时序，脚本 `scripts/gen_architecture_map_drawio.py` 生成）；PNG 为同布局备用渲染（`scripts/gen_architecture_map.py`），drawio 桌面版导出 PNG（scale 1.5）后可替换同名产物 |
| 密级 | 内部 |

## 修订记录

| 版本 | 日期 | 修订人 | 修订说明 |
| --- | --- | --- | --- |
| v0.1 | 2026-11-11 | FinRAG-Saturn 团队 | 初稿：架构推导、五域设计、功能设计、数据模型、API 契约、非功能与安全策略、工程骨架 |
| v0.2 | 2026-11-11 | FinRAG-Saturn 团队 | 补绘架构图：总体架构图 + 问答主链路时序图（drawio 双页主源 + PNG 备用渲染，见 3.1 与 5.2） |
| v0.3 | 2026-11-12 | FinRAG-Saturn 团队 | 一期编码落地：文档接入/索引/混合检索/引用拒答/会话/语料管理/权限审计全链路点亮；API 契约同步（会话历史、质量报告、AUDIT_VIEW） |

---

## 1. 引言

### 1.1 编写目的

本文档承接 FRS-RA-001《需求调研书》与 FRS-RA-002《业务需求图》，将业务需求转化为可实施的技术方案：

1. 论证服务架构形态（第 2 章），给出"按功能差异推导"的决策过程；
2. 定义总体架构与五大功能域到代码模块的映射（第 3 章）；
3. 明确技术选型与未确认约束（TQ-1~8）的默认假设与替换策略（第 4 章）；
4. 给出核心域接口契约（第 5 章）、数据模型（第 6 章）、功能项设计（第 7 章）与 REST API 契约（第 8 章）；
5. 定义非功能需求落地策略（第 9 章）、安全与合规设计（第 10 章）、风险应对（第 11 章）与工程规范（第 12 章）、分期计划（第 13 章）。

预期读者：架构与开发团队、测试团队、运维团队、安全合规评审人。

### 1.2 术语（增量）

| 术语 | 定义 |
| --- | --- |
| 核心域库 | 框架无关的纯 Python 包（`finrag_saturn.core` 等），不依赖 FastAPI/Streamlit/pydantic，承载全部业务规则 |
| Provider | 可替换外部能力适配器（LLM/Embedding/Rerank/向量库/存储），以 Protocol 接口隔离（对应 NF-08） |
| 语料（Corpus） | 按来源与权限策略划分的文档集合（如"研报库""法规库""内部制度库"） |
| 数据分级 | 文档敏感级：公开（public）/内部（internal）/敏感（sensitive），与权限模型联动 |
| 拒答 | 检索证据不足时明确回答"未在语料中找到依据"，不强行生成（F-08） |
| 忠实度 | 答案与所引用原文的一致程度，评测集口径量化（NF-04） |

其余术语沿用 FRS-RA-001 第 1.2 节。

### 1.3 与上游文档的追溯关系

| 上游条目 | 本文落点 |
| --- | --- |
| F-01~F-17 功能需求 | 第 7 章逐项设计表 |
| NF-01~NF-09 非功能需求 | 第 9 章落地策略 |
| TQ-1~TQ-8 待确认约束 | 第 4 章默认假设与替换策略 |
| R-01~R-08 风险 | 第 11 章风险→设计决策映射 |
| 业务需求图五域 | 第 3 章五域映射表 |
| 差异化主线（引用溯源·拒答·私有化·评测） | 第 5/7/10 章核心链路与合规设计 |

---

## 2. 服务形态推导（按功能差异）

### 2.1 功能差异维度分析

| 功能组 | 事务边界 | 一致性要求 | 延迟敏感度 | 部署约束 |
| --- | --- | --- | --- | --- |
| 知识接入（F-01~03） | 批处理，单文档状态机 | 最终一致（解析状态可查询即可） | 低（分钟级可接受） | 内网文件与存储 |
| 检索生成（F-04~06, F-08） | 只读查询 + 无状态推理 | 强（引用必须与检索结果对齐） | **高（NF-01 首字 ≤3s）** | 数据不出域（NF-05） |
| 问答交互（F-07, F-13, F-14） | 会话状态 | 弱（会话历史可容忍最终一致） | 高（流式输出） | 面向办公网用户 |
| 企业治理（F-09~11, F-15） | 管理操作 + 审计写入 | 强（审计不可丢） | 低 | 安全部门审查范围 |
| 运营增值（F-12, F-16, F-17） | 离线批处理 | 最终一致 | 低 | — |

**结论性观察**：五域中仅"知识接入 → 检索生成 → 问答交互"构成强耦合处理链，需要在同进程内以低延迟调用链组织（NF-01）；治理与运营域是侧翼支撑，**模块边界即可满足隔离需求，不构成进程边界的必要性**。

### 2.2 形态对比

| 维度 | 微服务拆分 | 模块化单体（选定） |
| --- | --- | --- |
| NF-01 首字 ≤3s | 跨服务 hop 增加尾延迟 | 同进程调用，检索/生成链路无网络 hop |
| NF-05 数据不出域 | 服务网格与分区策略复杂 | 单进程 + 私有网络策略即可控 |
| 团队规模（当前小型团队） | 多服务运维/联调成本高 | 单仓单包，认知与交付成本低 |
| F-15 开放 API | 天然支持独立扩容 | API 层水平扩容多实例即可（见 2.3） |
| NF-08 组件可替换 | 服务级替换 | **Protocol 接口级替换**（粒度更细、成本更低） |

**决策：模块化单体**——单 Python 包 `finrag_saturn`，分层为"核心域库 + FastAPI 服务层 + Streamlit 双前端"。微服务化收益仅在 F-15 开放 API 出现独立扩容需求时显现，届时将无状态 API 层多实例部署即可，无需重构核心域。

### 2.3 进程形态

```
┌─ Streamlit 问答端 (qa_app) ─┐   ┌─ Streamlit 管理端 (admin_app) ─┐
└──────────────┬──────────────┘   └───────────────┬────────────────┘
               └──────────────┬───────────────────┘
                              ▼  HTTP (REST /api/v1)
                    ┌─ FastAPI 服务层 (api/) ──────────────┐
                    │  routers: qa/documents/sessions/     │
                    │           audit/eval/health          │
                    └──────────────┬───────────────────────┘
                                   ▼  进程内调用
                    ┌─ 用例层 (services/) ─────────────────┐
                    └──────────────┬───────────────────────┘
                                   ▼
        ┌─ 核心域 (core/) ─────────────────────────────────────┐
        │  pipeline 编排：Authorizer→Retriever→Reranker→        │
        │  Generator(拒答+引用)→AuditLogger；ingest 状态机      │
        └──────┬───────────────────────────────────────────────┘
               ▼ Protocol 接口
        ┌─ 适配器 (adapters/) ─────────────────────────────────┐
        │  openai_compat (chat/embedding/rerank)、stores        │
        │  (sqlite/numpy向量)、parsers (pdf/docx/html/…)        │
        └──────────────────────────────────────────────────────┘
```

外部系统调用（F-15）与其他前端替换均走同一 REST API 层——管理端若升级为独立 Web 前端，成本为零。

---

## 3. 总体架构与五域映射

### 3.1 五域映射表（对齐 FRS-RA-002 业务需求图）

| 业务需求图功能域 | 功能项 | 包路径 | REST 路由 | UI 落点 |
| --- | --- | --- | --- | --- |
| 知识接入域 | F-01, F-02, F-03 | `core/ingest` + `adapters/parsers` + `adapters/stores` | `/api/v1/documents`、`/api/v1/index` | 管理端·文档接入页 |
| 检索生成域 | F-04, F-05, F-06, F-08 | `core/retrieval` + `core/generation` | `/api/v1/qa`（内部被调用） | 问答端·答案区 |
| 问答交互域 | F-07, F-13, F-14 | `core/pipeline` + `services/session_service` | `/api/v1/qa/sessions` | 问答端·会话区 |
| 企业治理域 | F-09, F-10, F-11, F-15 | `core/security` + `services/corpus_service` | `/api/v1/documents`、`/api/v1/audit`、开放 API | 管理端·语料/审计页 |
| 运营增值域 | F-12, F-16, F-17 | `services/eval_service`（骨架） | `/api/v1/eval` | 管理端·评测页 |

> 架构图（分层框图 + 问答时序图）见下；图形主源为 `docs/架构图-企业级金融RAG.drawio`（双页），由 `scripts/gen_architecture_map_drawio.py` 生成；PNG 为 matplotlib 同布局备用渲染。

![总体架构图](架构图-企业级金融RAG-总体架构.png)

**阅读指引**：自上而下六层单向依赖——Streamlit 双前端（问答端/管理端）→ FastAPI API 层（REST `/api/v1`，pydantic 仅此层）→ services 用例层（QAService 金色描边 = 一期问答核心链路）→ 核心域 `core/`（框架无关，QAPipeline 主链路 + 四域 + protocols 契约层）→ adapters 适配层（Protocol 实现）→ 基础设施。层间箭头标注调用方式；M1/M2/M3 对应第 13 章里程碑。问答主链路的逐步时序见 5.2 节时序图。

### 3.2 分层依赖规则

```
ui/  api/  →  services/  →  core/  →  types/config/exceptions
                        ↘ adapters/ ↗（实现 core 定义的 Protocol）
```

- `core/` 不得 import `api/`、`ui/`、`adapters/`（仅引用 Protocol 与数据类型）——以测试断言固化；
- `adapters/` 实现 Protocol，不得反向被 core import；
- `core/` 与 `types/config` 零第三方框架依赖（不 import fastapi/streamlit/pydantic），保证 NF-08 可替换性与可测试性。

---

## 4. 技术选型与 TQ 默认假设

### 4.1 选型表

| 组件 | 默认选择 | 备选（替换点） | 隔离接口 |
| --- | --- | --- | --- |
| 语言/运行时 | Python ≥3.10（3.13 验证） | — | — |
| 服务层 | FastAPI + uvicorn | 其他 ASGI 框架 | 限 `api/` 层，可整体替换 |
| 问答/管理前端 | Streamlit ×2 | Web SPA（走同一 API） | REST 契约（第 8 章） |
| LLM | OpenAI 兼容 Chat Completions 端点（内网网关或私有化 vLLM 等） | 任意兼容端点；国产开源 GLM/Qwen 系（TQ-3 确认后切换零成本） | `ChatProvider` |
| Embedding | OpenAI 兼容 embeddings 端点 | 本地模型 / 其他厂商 | `EmbeddingProvider` |
| Rerank | 可选启用（一期可关） | 交叉编码器 / Rerank API | `RerankProvider` / `Reranker` |
| BM25 | 内置实现（中文分词 + BM25） | ES（TQ-4 确认后） | `Retriever` |
| 向量检索 | numpy 暴力检索（万级~十万级切片可承载） | sqlite-vec / Milvus / PG（TQ-4） | `Retriever` / `Indexer` |
| 元数据/会话/审计存储 | SQLite（WAL 模式） | PostgreSQL（并发触发替换，见 9/NF-02） | `SessionStore` / `AuditLogger` / 文档元数据接口 |
| PDF 解析 | pypdf；表格与复杂版面留多引擎位（pdfplumber/PyMuPDF 二期引入） | 多引擎对比评测（R-01 应对） | `Loader`（formats 机制） |
| OFD 解析 | **一期不支持**（显式抛 `UnsupportedFormatError`） | 二期评估商业件/自研 | `Loader` |

新增运行时依赖须评审准入（第 12 章）；当前运行时依赖仅 httpx、numpy、pypdf、python-docx、openpyxl。

### 4.2 TQ-1~8 默认假设（待调研确认后修订）

| 约束 | 默认假设 | 若确认不同的替换路径 |
| --- | --- | --- |
| TQ-1 部署形态 | 内网私有化，单区部署 | 多分区时仅改网络配置与部署拓扑，代码零改动 |
| TQ-2 算力 | 无本地 GPU，走内网 LLM 网关 | ChatProvider/EmbeddingProvider 指向本地推理服务即可 |
| TQ-3 模型路线 | 不强制，OpenAI 兼容协议接入 | 切 GLM/Qwen 等兼容端点仅改配置 |
| TQ-4 向量库 | 无既定组件，SQLite + numpy | 实现 `Retriever/Indexer` 的 Milvus/ES 适配器 |
| TQ-5 网络隔离 | 办公网用户 → 服务区 → 数据区 | 部署拓扑调整，分层不变 |
| TQ-6 身份认证 | 一期本地用户表 + 请求头传递身份（`X-FinRAG-User`） | SSO/LDAP 对接在 `Authorizer` 前面加认证中间件 |
| TQ-7 存量系统 | 一期以文件上传接入 | 存量库 API 拉取作为 `Loader` 的新实现 |
| TQ-8 审计留存 | 默认 180 天，可配置（`audit_retention_days`） | 按安全部门要求改配置 |

---

## 5. 核心域设计

### 5.1 Protocol 接口总表

接口定义于 `core/protocols.py`（`typing.Protocol` + `runtime_checkable`），全部以数据类型（`types.py`）为参数/返回值：

| Protocol | 关键方法 | 职责 | 默认实现 |
| --- | --- | --- | --- |
| `Loader` | `load(source, *, meta) -> Document`（`formats: frozenset[str]`） | 单格式文档加载与元数据抽取 | `adapters/parsers/*` |
| `Chunker` | `chunk(doc, *, policy) -> list[Chunk]` | 按 ChunkPolicy 切片，表格整体不切 | `core/ingest/chunkers` |
| `Indexer` | `upsert / delete_document / rebuild -> IndexStats` | 双路索引写入与生命周期 | `adapters/stores`（BM25+向量） |
| `Retriever` | `retrieve(query, *, top_k, access: AccessFilter) -> list[RetrievalHit]` | 混合召回 + RRF 融合 + **权限过滤前置** | `core/retrieval/hybrid` |
| `Reranker` | `rerank(query, hits, *, top_k)` | 精排 | `core/retrieval/rerank` |
| `EmbeddingProvider` | `embed_documents / embed_query` | 向量化 | `adapters/openai_compat` |
| `ChatProvider` | `chat(messages, *, stream)` | 对话生成 | `adapters/openai_compat` |
| `RerankProvider` | `rerank(query, documents, *, top_k)` | 外部精排服务 | `adapters/openai_compat` |
| `Generator` | `generate(question, hits, history) -> Answer` | 受控生成（强制引用 + 拒答判定） | `core/generation/answer` |
| `Authorizer` | `access_filter(user) -> AccessFilter`；`authorize(user, action, resource)`（违规抛 `PermissionDeniedError`） | 权限模型 | `core/security/authz` |
| `AuditLogger` | `log(event)`；`query(...) -> list[AuditEvent]` | 审计写入与检索 | `adapters/stores/sqlite_store` |
| `SessionStore` | `create / append_message / history` | 会话持久化 | `adapters/stores/sqlite_store` |

### 5.2 问答主链路时序（一期核心）

```
QAService.ask(question, user, session)
 1 Authorizer.access_filter(user)          → AccessFilter（语料×分级可见范围）
 2 Retriever.retrieve(q, top_k, access)    → 候选 RetrievalHit（BM25+向量 RRF 融合，权限过滤前置）
 3 [Reranker.rerank]                        → 精排 Top-K（可配置关闭）
 4 Generator.generate(q, hits, history)     → Answer
     ├─ RefusalPolicy.should_refuse(...)    → 命中拒答条件则 refused=True
     └─ CitationBuilder                     → 答案标注 [1][2] 与 Citation 对齐
 5 SessionStore.append_message(...)         → 含 citations/refused/latency
 6 AuditLogger.log(QUERY/ANSWER|REFUSAL)    → 拒答同样入审计
```

![问答主链路时序图](架构图-企业级金融RAG-问答时序.png)

**阅读指引**：实线金箭头 = 调用，虚线 = 返回，蓝色 = 审计留痕，亮金 = 最终答复；Generator 便笺列出拒答三条件（F-08）与引用对齐（F-06）。该链路在 M2 里程碑点亮（第 13 章）。

### 5.3 接入主链路状态机

```
上传/登记 → pending → parsing(Loader→Chunker) → indexing(Indexer.upsert)
                    ↘ failed（错误留档，状态可查询 F-03/F-09）
增量：新文档 upsert；删除：delete_document；全量：rebuild（状态可查询）
```

---

## 6. 数据模型草案

存储默认 SQLite（单库多表；WAL）。实体与关键字段：

| 实体 | 关键字段 | 说明 |
| --- | --- | --- |
| `Document` | id, corpus_id, title, source_uri, format, **data_level**(public/internal/sensitive), **parse_status**(pending/parsing/indexing/indexed/failed), version, meta(json), **effective_date / expiry_date**, created_by, created_at | 法规时效字段支撑 R-06（现行/废止判定）；分级联动 F-10 |
| `Chunk` | id, doc_id, seq, text, page, section, **anchor(json)**, vector_ref | anchor 保存原文定位信息（F-13 高亮）；表格切片标记整体性 |
| `IndexState` | corpus_id, phase, doc_counts, chunk_counts, updated_at | F-03 索引状态查询 |
| `Session` / `Message` | session(id,user_id,title,created_at)；message(id,session_id,role,content,**citations_json**,**refused**,latency_ms) | F-07 会话历史；拒答留痕 |
| `User` | id, username, dept, role, disabled | 一期本地表，TQ-6 后接 SSO |
| `PermissionGrant` | subject(角色或部门) × corpus_id × data_level | 最小权限授权矩阵（R-03） |
| `AuditEvent` | id, ts, user_id, action, resource, detail(json), outcome | 事件清单见 10.3 |
| `EvalCase` / `EvalRun` | case(id,question,expected_citations,expected_answer)；run(id,case_set,metrics_json) | F-12 评测（二期） |

切片→向量引用：`Chunk.vector_ref` 指向向量存储中的位置；BM25 与向量索引均以 chunk_id 对齐，融合在检索层完成（RRF，常数 `rrf_k=60` 可配）。

---

## 7. 功能设计（F-01~F-17）

期次规则：一期 = F-01~F-11（全部 M 优先级，交付顺序见第 13 章，**问答纵切 F-04~08 最先**）；二期 = F-12~F-15；三期 = F-16；远期 = F-17。

| 编号 | 名称 | 期次 | 所属模块 | 依赖接口 | 关键设计点 | 验收要点 |
| --- | --- | --- | --- | --- | --- | --- |
| F-01 | 多格式文档接入 | 一期 | `services/ingest_service` + `adapters/parsers` | `Loader` | 上传与批量登记；按扩展名/MIME 路由到 Loader；OFD 显式不支持 | pdf/docx/html/xlsx/csv/txt 可登记入库；OFD 返回明确错误 |
| F-02 | 解析与切片 | 一期 | `core/ingest` | `Loader`+`Chunker` | `ChunkPolicy` 配置化（size/overlap/表格整体）；表格结构化留存；多引擎位（R-01） | 表格数值不丢失不错位；切片可配置 |
| F-03 | 索引管理 | 一期 | `adapters/stores` | `Indexer` | 增量 upsert / 删除 / 全量 rebuild；`IndexState` 可查询 | 增量后检索即时生效；rebuild 有状态与进度 |
| F-04 | 混合检索 | 一期 | `core/retrieval/hybrid` | `Retriever` | BM25（中文分词）+向量双路，RRF 融合；**AccessFilter 前置过滤** | 无权限语料不出现在任何召回中 |
| F-05 | 重排序 | 一期 | `core/retrieval/rerank` | `Reranker`/`RerankProvider` | 可配置启用；关闭时直接用融合序 | 启用后 Top-K 相关性提升（评测集度量） |
| F-06 | 引用溯源 | 一期 | `core/generation/citations` | `Generator` | 答案逐条标注 [n] ↔ Citation(doc_id,title,page,section,snippet) 对齐；前端一键跳转原文（NF-09） | 每条陈述可回链到原文段落 |
| F-07 | 多轮对话 | 一期 | `services/session_service` | `SessionStore` | 会话 CRUD、历史注入生成上下文、超长截断策略 | 追问能利用上文；会话可管理 |
| F-08 | 拒答机制 | 一期 | `core/generation/refusal` | `RefusalPolicy` | 三条件：检索为空 / 融合分低于 `refusal_min_score` / 生成端判定无依据；拒答话术固定并附最近似来源提示；**拒答入审计** | 无依据问题明确拒答，不编造 |
| F-09 | 语料管理后台 | 一期 | `services/corpus_service` + 管理端 | 文档元数据接口 | 文档列表/状态/删除/更新；解析质量报告（失败原因分类） | 管理员可完成全生命周期操作 |
| F-10 | 权限隔离 | 一期 | `core/security/authz` | `Authorizer` | 角色×部门×语料×分级的可见性矩阵；检索前过滤（非结果后过滤） | 越权查询零泄漏（含审计 AUTH_DENY） |
| F-11 | 全链路审计 | 一期 | `core/security/audit` | `AuditLogger` | 事件清单见 10.3；含拒答；留存期可配 | 审计可按用户/动作/时间检索 |
| F-12 | 评测工作台 | 二期 | `services/eval_service` | — | 标注集管理、回归运行、召回率/MRR/忠实度看板 | 指标可复现、可对比 |
| F-13 | 高亮定位 | 二期 | `ui/components/preview` | `Chunk.anchor` | PDF 原文定位 + 关键词高亮 | 引用跳转落到页/段 |
| F-14 | 结构化输出 | 二期 | `core/generation` | `Generator` | 要点/表格/摘要形态按场景选择 | 数值类答案以表格呈现且带出处 |
| F-15 | 开放 API | 二期 | `api/routers` | REST 契约 | 同一 API 层对内对外；鉴权与配额 | 第三方系统可集成问答 |
| F-16 | 订阅推送 | 三期 | — | — | 文档更新触发订阅通知 | — |
| F-17 | 多模态理解 | 远期 | — | — | 研报图表内容理解 | — |

---

## 8. REST API 契约（草案 v1）

统一前缀 `/api/v1`；错误模型 `{code, message, detail}`；一期身份经 `X-FinRAG-User` 头传递（TQ-6 确认后升级为标准鉴权）。

| 方法与路径 | 用途 | 对应功能 |
| --- | --- | --- |
| `POST /api/v1/qa/ask` | 单轮问答（含引用/拒答结果） | F-04~06, F-08 |
| `GET /api/v1/qa/sessions` / `DELETE /api/v1/qa/sessions/{id}` | 会话列表/删除 | F-07 |
| `GET /api/v1/qa/sessions/{id}/messages` | 会话历史（含引用/拒答留痕） | F-07 |
| `POST /api/v1/qa/sessions/{id}/messages` | 会话内追问 | F-07 |
| `POST /api/v1/documents` | 上传/登记文档 | F-01 |
| `GET /api/v1/documents` / `DELETE /api/v1/documents/{id}` | 文档列表（按权限过滤）/删除 | F-09/F-10 |
| `GET /api/v1/documents/quality?corpus_id=` | 解析质量报告（状态分布/失败原因） | F-09 |
| `GET /api/v1/documents/{id}/status` | 解析与索引状态 | F-03/F-09 |
| `POST /api/v1/index/rebuild` | 全量重建索引 | F-03 |
| `GET /api/v1/index/stats` | 索引统计 | F-03 |
| `GET /api/v1/audit/events` | 审计检索（管理员） | F-11 |
| `POST /api/v1/eval/runs` | 发起评测运行（二期） | F-12 |
| `GET /healthz` | 健康检查 | NF-07 |

一期（当前）：除 `POST /api/v1/eval/runs`（F-12，二期）返回 501 外，其余端点均已点亮；
错误统一返回 `{code, message, detail}`（403/404/400/502/500 映射见 `api/app.py`）。

---

## 9. 非功能落地策略

| 编号 | 设计杠杆 | 度量方式 |
| --- | --- | --- |
| NF-01 首字≤3s / 端到端≤10s（P95） | 流式生成（ChatProvider.stream）；检索预算（candidate_k 上限 + 超时）；rerank 可关 | 链路埋点 latency_ms 分位统计 |
| NF-02 ≥50 并发会话 | 无状态 API 层多实例；SQLite WAL；Provider 连接池与超时；**并发或写入争用超限时切换 PG/Milvus 适配器（同 Protocol）** | 压测（50 并发会话 P95 达标） |
| NF-03 可用性 ≥99.5% | 单体少组件依赖；索引重建不停服务（增量优先）；健康检查 | 可用性监控（/healthz 探活） |
| NF-04 忠实度 ≥95% | 强制引用对齐 + 拒答 + 评测门禁（二期工作台，回归不达标阻塞发布） | 评测集忠实度指标 |
| NF-05 不出域 | 全部组件内网部署；无第三方公有云调用；传输 TLS | 部署审计 + 出网白名单 |
| NF-06 分级与留存 | data_level 贯穿存储/检索/权限；审计留存期配置 | 安全部门评审 |
| NF-07 可维护 | 全参数配置化（Settings）；/healthz + 指标暴露预留 | 配置覆盖率、告警接入 |
| NF-08 可替换 | 全部外部能力经 Protocol；core 零框架依赖 | 适配器替换演练（如切 PG 仅动 adapters） |
| NF-09 易用 | 引用一键跳转原文；固定免责声明展示 | 用户测试（零培训上手） |

---

## 10. 安全与合规设计

### 10.1 数据分级与操作矩阵

| 分级 | 入库 | 检索可见 | 导出/复制 |
| --- | --- | --- | --- |
| 公开（公告/法规公开部分） | 管理员 | 全员 | 允许 |
| 内部（研报/舆情） | 管理员 | 按语料授权角色 | 允许，留审计 |
| 敏感（内部制度分级部分） | 管理员 + 安全审批 | 显式授权人员 | 默认禁止，例外审批 |

### 10.2 权限模型（R-03 最小权限）

- 一期采用"角色 × 部门 × 语料 × 分级"静态授权矩阵（`PermissionGrant`），检索**前置过滤**（AccessFilter 注入召回），杜绝结果后过滤的泄漏面；
- `Authorizer.authorize` 独立把关管理类操作（上传/删除/重建/审计查看）；
- 违规尝试记 `AUTH_DENY` 审计事件。

### 10.3 审计事件清单（F-11）

`QUERY`（提问）、`ANSWER`（作答，含引用清单摘要）、`REFUSAL`（拒答，含原因）、`DOC_UPLOAD`、`DOC_DELETE`、`INDEX_REBUILD`、`AUTH_DENY`、`AUDIT_VIEW`（审计查看本身留痕）。字段：时间、用户、动作、资源、详情（json）、结果；按 `audit_retention_days` 定期清理。

### 10.4 内容安全

- 提示词注入防护：检索内容以定界符包裹进入提示词，系统提示与语料内容隔离；
- 所有答案固定展示免责声明："由 AI 生成，仅供参考，以原文为准"；
- 对外服务前按《生成式人工智能服务管理暂行办法》完成备案评估（二期）。

---

## 11. 风险 → 设计决策映射

| 风险 | 映射的设计决策 |
| --- | --- |
| R-01 解析质量 | `Loader` formats 机制预留多引擎（4.1）；表格整体切片（F-02）；解析质量报告（F-09） |
| R-02 幻觉 | 拒答三条件（F-08）+ 强制引用对齐（F-06）+ 评测门禁（NF-04） |
| R-03 权限复杂度 | 一期静态授权矩阵 + 检索前置过滤（10.2），最小实现 |
| R-04 算力不足 | Provider 可切换量化/小模型；rerank 可关（NF-01/02） |
| R-05 期望过高 | 功能边界以本文档为准，验收要点逐项可查（第 7 章） |
| R-06 法规时效 | Document 生效/废止日期字段 + 检索过滤现行有效（第 6 章） |
| R-07 需求蔓延 | 一期锁定 F-01~11，问答纵切优先（第 13 章） |
| R-08 开源协议 | 依赖准入评审（12.3），当前运行时依赖均为宽松协议 |

---

## 12. 目录结构与编码规范

### 12.1 工程结构

```
finrag-saturn/
├── pyproject.toml          # hatchling；extras: api / ui / dev
├── README.md  .env.example  .gitignore
├── docs/                   # FRS-RA-001/002/003 等文档
├── scripts/                # 文档图形生成脚本
├── src/finrag_saturn/
│   ├── types.py config.py           # 数据类型 / 配置（零框架依赖）
│   ├── core/                        # 核心域：protocols, exceptions, pipeline,
│   │   │                            #   ingest/, retrieval/, generation/, security/
│   ├── adapters/                    # openai_compat/ stores/ parsers/（Protocol 实现）
│   ├── services/                    # 用例编排：qa/ingest/corpus/session/eval
│   ├── api/                         # FastAPI：app 工厂 + routers + pydantic schemas
│   └── ui/                          # streamlit：qa_app / admin_app + components/
└── tests/                           # import 冒烟 / 协议 / 配置 / API / 分层断言
```

### 12.2 编码规范

- 全量 type hints；模块级中文 docstring 说明职责；
- `core/` 禁止 import `api/`、`ui/`、`adapters/`（测试 `test_layering.py` AST 断言）；
- `core/` 禁止 import fastapi/streamlit/pydantic；
- 异常统一继承 `FinragError`；桩模块统一抛 `NotImplementedError`。

### 12.3 依赖准入

新增**运行时**依赖需评审（协议、必要性、替代方案）；开发依赖（pytest/ruff 等）不设限。当前运行时：httpx、numpy、pypdf、python-docx、openpyxl；extras：fastapi、uvicorn（api）、streamlit（ui）。

---

## 13. 分期实施规划

| 里程碑 | 范围 | 验收口径 | 状态 |
| --- | --- | --- | --- |
| M0 工程骨架 | 目录/接口/配置/测试骨架，/healthz 可用 | pytest 全绿、分层断言通过、双端可启动 | 已完成 |
| M1 接入纵切 | F-01~F-03 | 样例语料入库可查状态 | 已完成 |
| **M2 问答纵切（一期核心）** | F-04~F-08：检索→精排→引用→拒答→多轮 | 问答+文档回复端到端可用；拒答与引用可演示；NF-01 埋点就位 | 已完成 |
| M3 治理补全 | F-09~F-11 | 管理端全生命周期 + 权限隔离 + 审计检索 | 已完成 |
| 二期 | F-12~F-15 | 评测门禁 + 高亮 + 结构化输出 + 开放 API |
| 三期/远期 | F-16 / F-17 | 另行立项 |

---

## 14. 附录：追溯总表

| F 编号 | 域 | 模块 | Protocol | API | UI | 期次 |
| --- | --- | --- | --- | --- | --- | --- |
| F-01 | 知识接入 | ingest_service/parsers | Loader | POST /documents | 管理端 | 一期 |
| F-02 | 知识接入 | core/ingest | Loader, Chunker | POST /documents | 管理端 | 一期 |
| F-03 | 知识接入 | adapters/stores | Indexer | /index/* | 管理端 | 一期 |
| F-04 | 检索生成 | core/retrieval | Retriever | POST /qa/ask | 问答端 | 一期 |
| F-05 | 检索生成 | core/retrieval | Reranker | POST /qa/ask | 问答端 | 一期 |
| F-06 | 检索生成 | core/generation | Generator | POST /qa/ask | 问答端 | 一期 |
| F-08 | 检索生成 | core/generation | RefusalPolicy | POST /qa/ask | 问答端 | 一期 |
| F-07 | 问答交互 | services/session | SessionStore | /qa/sessions* | 问答端 | 一期 |
| F-13 | 问答交互 | ui/components | — | — | 问答端 | 二期 |
| F-14 | 问答交互 | core/generation | Generator | POST /qa/ask | 问答端 | 二期 |
| F-09 | 企业治理 | services/corpus | 元数据接口 | /documents* | 管理端 | 一期 |
| F-10 | 企业治理 | core/security | Authorizer | 全部端点 | — | 一期 |
| F-11 | 企业治理 | core/security | AuditLogger | GET /audit/events | 管理端 | 一期 |
| F-15 | 企业治理 | api/ | REST 契约 | /api/v1/* | — | 二期 |
| F-12 | 运营增值 | services/eval | — | POST /eval/runs | 管理端 | 二期 |
| F-16 | 运营增值 | — | — | — | — | 三期 |
| F-17 | 运营增值 | — | — | — | — | 远期 |

---

*本文档由 FinRAG-Saturn 团队维护，转载与外发需经项目负责人批准。*
