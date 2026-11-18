# 切片改造实施方案 v2（P0-1..P0-4 一期；P0-5/P0-6 阶段 2）

> 角色：Agent2（架构师）｜日期：2026-11-16（v2 定稿）｜基线分支：`feature/admin-dev`（存在未提交改动，严禁 git 写操作）
> 基线（实测）：`pytest tests --collect-only -q` 收集 **207** 项（Agent1 评审时为 202；`tests/test_ingest_async.py` 被外部扩充 9→14 测试后 +5）；全量 `pytest tests -q` 为 **207 passed, 1 warning in 419.59s**；`ruff check src` 全绿（ruff 0.17.3）。
> 环境：`.venv/Scripts/python.exe`，Python **3.13.1**，Windows 10。方案中的性能数字均为此环境实测。
> 图形主源：`docs/架构图-切片改造方案.drawio`；PNG 为 drawio CLI 1.5x 导出产物，二者均在 `docs/`。
> 本文是 Agent3 的唯一实施依据；Agent4 按第 8 节交叉测试；Agent5 按第 9 节验收。

## 编号说明

- **Agent1 评审编号**（v2 修订记录中的 P0-1..P0-5、P1-1..P1-11）：P0-1 性能、P0-2 PDF 跨块、P0-3 TOC/条款、P0-4 表格 char 契约、P0-5 前缀回滚；P1-x 见评审报告。
- **原方案功能编号**（§0.2、§10 中的 P0-1..P0-4）：P0-1 表格行组、P0-2 上下文前缀、P0-3 结构识别、P0-4 token 预算。
- 两者不同；Agent3 实施时以“功能编号 + 章节”定位，不以 P0 数字单独引用。

## v2 修订记录（Agent1 评审 → 本版）

| 评审项 | 修订摘要 | 章节 |
|---|---|---|
| P0-1 性能门不可达 | 删除“每窗口遍历全部保护区间”和“游标可选”；改为 **切点 ±64 有界邻域 + 宽泛预过滤 + 精确正则复核**，句读回退改为 window-scoped `finditer` + `deque(maxlen=1)`；给出 O(n) 证明、真实 10.9MB 实测（0.43–0.55s，0 个 token 被切）和最坏情况 | §4.5、§5.3、§9 |
| P0-2 PDF 跨块标题栈重置 | `FixedWindowChunker.chunk` 增加文档级 `running_path/running_clause`，逐 block 传递 `seed_path/seed_clause`；换文档重置；结构门必须真实 PDF/离线抽取 fixture，skip 不算通过 | §4.4、§4.8、§8.2、§9 |
| P0-3 TOC/条款识别失效 | `_TOC_RE` 增加制表符/连续空格+页码；DOCX 显式跳过 `toc*` 样式与目录区域；`_CLAUSE_RE` 提前到长度/句号拒绝之前；区分“路径非空”与“路径正确” | §4.4、§4.9、§8.2 |
| P0-4 表格 char span 与 chunk.text 冲突 | 采用方案 A：`data_char_*`、`header_char_*`、`title_char_*` 分离；`char_start/char_end` 定义为源文本包络；`char_exact` 标记是否可单 span 还原；行组文本明确为合成文本 | §3.2、§4.6、§4.8、§5.2、§5.6、§8.2 |
| P0-5 前缀回滚不生效 | `index_text`/`prompt_suffix`/`prefix_for` 增加运行期 `prefix_enabled: bool`；由 Settings/Container 注入；配置关闭时忽略 anchor 的 `context_version`；明确已持久化向量需重建才能完全回滚 | §4.7、§4.10、§4.11、§7.4 |
| P1-1 floor=64 突破预算 | 有前缀预留时 `floor=0`；Settings 校验 `max_tokens*chars_per_token >= 164`（前缀开启时）；新增 T-TOK-04 边界用例 | §3.1、§4.2、§4.3 |
| P1-2 warning 无落点 | anchor 增加 `warnings: list[str]`（错误码、去重、最多 3 条）；chunker 聚合 `Piece.warning`/`TablePiece.warnings`；`anchor_truncated` 占用末位 | §3.2、§4.8、§8.2 |
| P1-3 表格前缀 60 字冲突 | 表头前缀只取前 40 字符 + `…`；总前缀 ≤100；T-CTX-02 增加长表头精确断言（`table_header` 字段仍可 200 字符） | §4.7、§5.5 |
| P1-4 基线 193 | 全文改为实测基线：Agent1 评审时为 **202**，当前因 `tests/test_ingest_async.py` 被外部扩充（407→673 行、9→14 测试）而为 **207**；注明收集命令与全量耗时 | 文首、§7.1、§8.3、§9 |
| P1-5 `_Draft.section` 未定义 | 明确 `d.section = span.section_path[-1] if span.section_path else block.get("section")`；表格块沿用块 section/sheet | §4.8 |
| P1-6 keep_table_whole=False 回退不符 | 回退分支改用 `p.size`/`p.overlap`（旧窗口行为），anchor 不写表头字段；补回归测试 | §3.1、§4.8、§8.2 |
| P1-7 数值多重集归一化不完整 | 新增统一归一化：源/输出都剔除 title/header/unit 行，并排除首列行标签后比较；重复 label 单独计数为 warning；同一函数处理两侧 | §4.14、§5.9 |
| P1-8 禁止真实 PDF 与结构门矛盾 | 默认测试仍禁止真实网络/PDF；语料门为 **opt-in**，允许真实 PDF/DOCX，只能由 Agent4/Agent5 手动运行；skip 不得记为通过；结构门用真实 PDF 或提交离线抽取 fixture | §1.3、§8.1、§9 |
| P1-9 单元格拆分 row 区间冲突 | 允许拆分块共享同一 `row_start=row_end`，增加 `cell_part`（1-based）与 `cell_split` warning；属性测试按 cell_part 还原 | §4.6、§5.2 |
| P1-10 “首行均为表头”与标题重复冲突 | 统一措辞为“每块首部包含表头（标题行可选前置）”；规则固定顺序 `title? / header / unit? / data` | §1.1、§4.6、§9 |
| P1-11 anchor p95 未证 | 实测 240 条代表性 anchor：p50=680B、p95=742B、p99=742B、max=772B；字段 cap + `_finalize_anchor` 序列化硬上限 2048B；新增 T-CHK-07 | §3.2、§3.4、§8.2、§9 |
| P2-1..12 | 见 §13：tokenizer 抽查、合并 span、`table_max_rows` 仅切分时生效、表格启发式 warning、`" | "` 转义、表头统一截断、DOCX 表格文档顺序、drawio、ruff 范围、mock/真实语料拆分、提示词 `[n]` 清洗、structure_enable 回滚语义 | §13 |
| 异步接入 | 新增异步链路说明：`/api/v1/documents/async` → `prepare`（PENDING）→ `IngestRunner` 单 worker → `process`（materialize/解析/`chunk`/删旧/upsert）；`chunk()` 每次调用独立，无跨文档状态；`test_ingest_async.py` 纳入回归 | §2.5、§4.8、§4.13、§8.2 |

更正两个输入前提：

1. `tests/test_ingest_async.py` **存在**（673 行、25,829 B、14 个测试；Agent1 评审时为 407 行、9 个测试），其中第 139/175 行仍使用 `ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)`；本方案引用有效。
2. 基线是 **207** 项测试（Agent1 评审时 202），不是 193；所有验收门按实际 `pytest tests --collect-only -q` 计数（当前 207）+ 新增测试执行。

### 实测环境与脚本

- 脚本：`C:\Users\Bobby\AppData\Local\Temp\agent2_revision_sim.py`（仓库外，只读模拟；不修改 `src/`/`tests/`）。
- 语料：`D:/workspace/AI-RAGFinance/docs/测试资料`（100 份）。
- 解释器：`D:\workspace\AI-RAGFinance\finrag-saturn\.venv\Scripts\python.exe`，Python 3.13.1。

| 实测项 | 关键数字 |
|---|---|
| Apple 10-K 10,902,198 字符（真实 77,716 个保护 token） | `split_windows(size=800, overlap=120)` 全量 **17,197** 块，**0.287–0.545s**，最大块 **800**，34,394 个切点中 **0** 个落在 token 内部 |
| 无数字合成 10,902,200 字符 | 16,033 块，**0.437–1.069s**，最大块 800 |
| 数字密集合成 10,900,000 字符（日期/金额/%） | 15,983 块，**0.679–0.777s**，最大块 795 |
| 三一重工 2025 年报 PDF（250 页） | 逐块扫描 340/711=**47.8%** 路径非空（Agent1 按另一 draft 计数口径为 48.3%，均远低于 60%）；carry 709/711=**99.7%**；两页继承用例 page2 首 chunk 路径=`["第三章 业务规则"]` |
| 上交所交易规则 DOCX（483 段） | v1 候选标题 60 个（30 个 `toc*`）；v2 候选 30 个（0 个 TOC）；解析器跳过 31 段；31 spans，30 条路径（96.8%），路径含 TOC=**0** |
| 审核规则 DOCX（191 段，58 条条款，36 条 >60 字） | 条款召回 v1 **0/58**，v2 **58/58**；`split_sections` 带 clause 的 span 58/67 |
| 82K CSV（82,542 字符，801 行） | 73 个行组，最大 **1,274** 字符（≤1,275）；第 1 组 `char_exact=True`，第 2 组 `False` 且非源连续子串；统一归一化后数值多重集 missing=**0**（旧口径 missing=2） |
| anchor 代表性样本（240 条） | p50=**680B**、p95=**742B**、p99=**742B**、max=**772B**；字段 cap 合成 2,566B → `_finalize_anchor` 后 **1,976B** |
| 异步隔离 | 文档 A 产生路径后，文档 B 的 `running_path` 为空（无跨文档泄漏） |

## 0. 摘要与一期范围

### 0.1 现状差距（Agent1/v2 实测）

| 现象 | 实测数据 | 根因 |
|---|---|---|
| 大表整块直投 | 82,542 字符 CSV → 1 个 chunk | `keep_table_whole=True` 无条件生效 |
| 表格语义丢失 | 表格 chunk 无表头/行号；切分后不可读 | anchor 只有 title/source_uri/format |
| 结构识别缺失 | 年报 PDF 250 页逐块路径覆盖 47.8%；法规 DOCX 大量 TOC 行被当标题 | 解析器与 chunker 均不做/做不好标题识别 |
| 跨页章节丢失 | PDF 每页一个 block，逐块扫描覆盖率 47.8% | 无文档级 running_path |
| 超长条款被窗口硬切 | 19,854 字符法规被切成 31 块，可能切断条款/数字 | 固定窗口 + 句读回退，无条款边界与数字守卫 |
| 检索缺少来源语境 | 切片首段常以“本公司/上述”开头 | 无上下文前缀 |
| 无 token 上限 | 800 字符窗口与 embedding 512/8192 token 限制无关联 | 只有字符窗口，无预算概念 |

### 0.2 一期（必做，本周期）

| 编号 | 内容 | 主要文件 | 预估 |
|---|---|---|---|
| P0-1 | 表格行组切分：表头/单位重复、行组硬上限、单行超限按单元格切 | `core/ingest/tables.py`（新）、`common.py`、`chunkers.py` | 1.5 人日 |
| P0-2 | 确定性上下文前缀：纯函数、不入库、可重建、运行期开关 | `core/ingest/context.py`（新）、`hybrid_index.py`、`prompts.py`、`answer.py` | 1.0 人日 |
| P0-3 | 结构识别：标题层级、条款边界、TOC 排除、跨 block 继承 | `core/ingest/headings.py`（新）、`docx.py`/`html.py` | 1.5 人日 |
| P0-4 | token 预算 + 数字守卫 + 边界合并/重叠规则 | `core/ingest/tokens.py`、`windows.py`（新）、`chunkers.py` | 1.5 人日 |
| 合计 | 含自测与联调 | | 5.5-6.5 人日 |

### 0.3 阶段 2（已实施，2026-11-17）

- P0-5 生成端预算：`max_context_chars` 裁剪、相邻窗口重叠去重、Citation 编号对齐；
  实现于 `core/generation/budget.py` + `core/pipeline.py` + `core/generation/answer.py`。
- P0-6 接入前校验：chunk 数 / 最大 token / 表头 / section 覆盖 / 数值多重集 → 审计
  detail，且在删除旧切片之前执行；实现于 `core/ingest/quality.py` +
  `IngestService.process` + `CorpusService.quality_report`。

### 0.4 实施顺序

`types/config → tokens → windows → headings → tables(+common) → context → chunkers → hybrid_index/prompts/answer → bootstrap → 异步回归 → 全量回归 → 性能/语料验收`。阶段 2 在阶段 1 合入后单独提交。异步链路不新增组件，只要求 `IngestService.process` 内的 `chunker.chunk(doc, policy=...)` 在同一文档内维护 running 状态、每次调用重置。

## 1. 目标 / 非目标 / 兼容性约束

### 1.1 目标（可量化）

1. 82K 级 CSV：每 chunk ≤ 1275 字符（默认配置），**每块首部包含表头（标题行可选前置）**，单位行随块重复，行区间连续可追溯；单元格拆分块允许同一行重复并带 `cell_part`。
2. 结构覆盖率（chunk.anchor.section_path 非空）：DOCX 法规 ≥ 80%，年报 PDF ≥ 60%，HTML ≥ 80%；统计必须同时报告“路径非空”和“路径正确”（不含 TOC 标记、样例路径符合预期）。
3. 新接入切片 100% 带 `anchor.strategy_version=2`；前缀由 anchor + 运行期开关纯函数重建，零额外落库字段。
4. 数字/日期/金额/百分比不被切点切断；硬上限不可突破（病态超长 token 除外，必须带 `protected_token_hard_cut` warning）。
5. 既有 **207** pytest 不改断言全过；`ruff check src` 0 告警；不要求 `ruff check tests`（tests 现有 311 个历史 lint 错误：306 E501、3 UP035、2 F401）。
6. 性能：10.9MB TXT 全量 `split_windows` ≤ 2s；82K CSV ≤ 0.3s；窗口算法在 `overlap <= size/2` 前提下属 O(n)（见 §5.3）。
7. 异步接入 `/api/v1/documents/async` 全链路回归通过；同一 worker 串行解析多个文档时，`chunk()` 不泄漏上一文档的路径/条款。

### 1.2 非目标（本期明确不做）

新增三方依赖、OCR/版面引擎、SQLite 表结构变更、SemanticChunker 实现、RAPTOR/GraphRAG、Late Chunking、LLM Contextual Retrieval、父子块、P1 画像、原子重索引、自动重切存量文档、为表格新增 `rows` 字段、真实 PDF 解析进入默认测试套件（仅 opt-in 语料门）。

### 1.3 兼容性硬约束

| 约束 | 说明 |
|---|---|
| `ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)` | 行为不变：窗口 ≤ 200，seq 连续，page/section/anchor.title 保持 |
| 880 字符表格测试 | 必须仍为 1 块且 `chunk.text == table`（原样返回，不做任何归一化） |
| 提示词断言 | `tests/test_generation.py:97` 要求 `"[1] 营业收入12.5亿元"` 连续出现；提示词必须 `[n] 原文` 在前，来源行另起 |
| 检索测试 | 直接构造、无 `strategy_version`/`context_version` 的 Chunk 不得被加前缀（旧行为） |
| 存储 | `chunks` 表不加列；新元数据只进现有 `anchor TEXT` JSON；`documents.meta` 不加 `rows` 大字段 |
| 默认测试离线 | 默认 `pytest tests` 使用假 embedder/假 loader，禁止真实网络与真实 PDF/DOCX 解析；**opt-in 语料门例外**（§8.1/§9），允许读取真实语料，但不得联网 |
| 分层 | `test_layering.py`：core 不得 import adapters/api/ui；本次新增均为 core 内部依赖或 adapters→core |
| 异步路径 | `/documents/async` 返回 202 后由 `IngestRunner` 单 worker 执行；`IngestService.prepare/process` 的状态机与版本+1/先删后 upsert 顺序不变 |

## 2. 总体设计

### 2.1 数据流（同步与异步共用 core）

```
上传/本地路径
  → [同步] POST /api/v1/documents
  → [异步] POST /api/v1/documents/async → prepare() 写入 PENDING → 202
           → IngestRunner.queue → 单守护 worker → process()
  → process(): PARSING → loader/parser（file_id 时 storage.materialize 临时文件）
  → blocks(text/page/section[/section_path][/clause]/is_table)
  → chunker.chunk(doc, policy)：文档级 running_path/running_clause（每次调用重置）
       → headings.split_sections（章节/条款边界，TOC 排除，seed 继承）
       → 三分支：
            表格 → tables.split_table（标题/表头/单位识别，行组 ≤ table_max_rows 且 ≤ 1275 字符）
            结构 → 每个章节/条款 span：短则整段，超长才 windows.split_windows（仅 span 内 overlap）
            兜底 → 无结构文本按 windows.split_windows（数字守卫 + 句读回退）
       → 片段合并（仅同 section_path + clause、非表格、≤ 合并上限；char_exact=False）
       → anchor（strategy_version=2, section_path, clause, data/header/title char spans, char_exact…）
  → context.prefix_for / index_text（运行期 prefix_enabled）
  → [旧切片删除] indexer.delete_document(doc.id) → indexer.upsert(chunks)
  → INDEXED → BM25/vector/prompt 使用 index_text；snippet 仍用 chunk.text
  → 测试与验收门（回归/语料/结构/性能/契约/提示词/异步）
```

### 2.2 架构图与导出

- 图形主源：`docs/架构图-切片改造方案.drawio`（由 `scripts/gen_chunking_upgrade_drawio.py` 生成，单页）。
- PNG：`docs/架构图-切片改造方案.png`。
- 重生成命令（Agent3/Agent5 可直接执行）：

```bash
.venv/Scripts/python.exe scripts/gen_chunking_upgrade_drawio.py
"C:/Program Files (x86)/draw.io/draw.io.exe" -x -f png -s 1.5 \
  -o "docs/架构图-切片改造方案.png" "docs/架构图-切片改造方案.drawio"
```

### 2.3 模块依赖

```
types.ChunkPolicy ← config.Settings ← bootstrap
chunkers ─→ headings / tables / windows / tokens / context
tables  ─→ windows（仅单元格超长时）
windows ─→ tokens（预算由 chunkers 计算后传入）
hybrid_index ─→ context.index_text(chunk, prefix_enabled=...)
prompts/answer ─→ context.prompt_suffix(chunk, prefix_enabled=...)
quality(P0-6) ─→ tokens + anchor
```

### 2.4 设计原则

1. 原文零改写：`chunk.text` 对正文永远是源文本连续切片；表格行组例外，是含重复表头/单位/标题的**合成文本**，由 `char_exact` 明确标记。
2. 可重建：前缀是 `chunk.anchor` + 运行期 `prefix_enabled` 的纯函数，重载/重建索引结果确定。
3. 边界优先于长度：章节/条款边界优先；仅在超长条款内部允许 overlap；表格永不合并。
4. 硬上限优先于语意：数字守卫让位于 `size` 硬上限，病态 token 允许切并写 warning。
5. 确定性与可测：无随机、无时间、无模型调用；所有阈值来自 policy。
6. O(n)：窗口内单次扫描 + 有界邻域检测；禁止每窗口遍历全部保护区间或全量 `finditer`。

### 2.5 异步接入链路（新增强调）

- 路由：`src/finrag_saturn/api/routers/documents.py` 的 `POST /api/v1/documents/async` 返回 **202**，`Location` 指向文档详情；重复提交在途文档时返回 `deduplicated=true`。
- 服务：`IngestService.prepare(...)` 只做 PENDING 落库与返回 document_id；`IngestService.process(document_id)` 负责状态机（PARSING → INDEXING → INDEXED/FAILED）、`file_id` 时 `storage.materialize` 临时文件、加载/解析、`chunker.chunk(doc, policy=self.policy)`、`had_previous` 时 `indexer.delete_document(doc.id)`、`indexer.upsert(chunks)`。
- 单 worker：`IngestRunner` 用 `queue.Queue` + 单个守护线程；`recover()` 在启动时把 PENDING 重新入队、把 PARSING/INDEXING 置 FAILED；`wait()` 仅测试使用。
- 分块器约束：`chunk()` 每次调用重新初始化 `running_path=()`、`running_clause=None`；running 只在同一文档的 blocks 之间传递。**不得**把路径/条款放到实例属性或全局缓存。
- 新字段只进 `anchor` JSON，不改 SQLite schema；版本+1 的“先删旧切片、再 upsert 新切片”顺序保持不变。
- 回归：`tests/test_ingest_async.py`（14 个测试，673 行）必须全过；新增 T-CHK-09（两文档顺序 chunk，第二文档首块路径为空）与 T-INT-06（异步接口 202→INDEXED→chunk 含 strategy_version=2）。

## 3. 数据模型与 anchor 契约

### 3.1 ChunkPolicy 扩展（`src/finrag_saturn/types.py`）

| 字段 | 类型 | 默认 | 语义 |
|---|---|---|---|
| `size` | int | 800 | 字符窗口（既有） |
| `overlap` | int | 120 | 窗口重叠（既有；仅超长 span 内部生效） |
| `keep_table_whole` | bool | True | 既有；True=走表格行组切分；False=应急回退**旧窗口**（`size=p.size`、`overlap=p.overlap`，不重复表头） |
| `min_chunk_chars` | int | 50 | 既有；碎片合并阈值 |
| `max_tokens` | int | 1024 | 单 chunk（含前缀预留）embedding/BM25 token 预算 |
| `table_max_tokens` | int | 1500 | 表格 chunk token 预算 |
| `table_max_rows` | int | 40 | 每个表格行组的数据行上限（**仅在必须切分时生效**） |
| `token_safety` | float | 0.85 | 预算安全系数 |
| `chars_per_token` | float | 1.0 | 字符→token 折算（中文 1.0；纯英文语料可调高） |
| `structure_enable` | bool | True | 结构识别/条款边界开关（回滚用） |
| `context_prefix_enable` | bool | True | 前缀生成开关（落库时决定是否写 `context_version=1`） |

有效预算（`tokens.effective_chars`）：

```python
def effective_chars(max_tokens, *, chars_per_token=1.0, safety=0.85,
                    reserve_prefix_chars=0, floor=64):
    budget = int(max_tokens * chars_per_token * safety)
    if reserve_prefix_chars:
        floor = 0  # P1-1：有前缀预留时不得用 floor 突破硬预算
        budget = min(budget, int(max_tokens * chars_per_token) - reserve_prefix_chars)
    return max(floor, budget)
```

- 默认：`window_size=min(800, 870)=800`；`table_budget=min(1275, 1400)=1275`。
- 880 字符测试表 ≤1275 → 原样 1 块；`size=200` 测试 → `200`。
- 前缀开启时 Settings 必须满足 `max_tokens*chars_per_token >= 164`；否则 `effective_chars` 返回 ≤0，`FixedWindowChunker` 抛 `ValueError`（T-TOK-04），禁止静默生成 0 字符窗口。
- `overlap` 在 chunker 内 `min(overlap, size//2)`（size>1），用于 O(n) 证明；既有测试 overlap 均 ≤ size/2，行为不变。

### 3.2 anchor 契约（仅写 `chunks.anchor` JSON）

| 字段 | 类型 | 必填 | 上限/说明 |
|---|---|---|---|
| `title` | str | 是 | 文档标题，写入前 ≤80 字符 |
| `source_uri` | str | 是 | 来源路径/upload://，≤200 字符（超长时保留可读尾段 + 哈希前缀） |
| `format` | str | 是 | 既有 |
| `strategy_version` | int | 是 | 本期固定 2；旧数据缺省视为 1 |
| `context_version` | int | 否 | **落库时**前缀开启且成功生成时为 1；运行期是否使用由 `prefix_enabled` 再判定 |
| `block_index` | int | 是 | 在 `doc.meta["blocks"]` 中的下标 |
| `block_kind` | str | 是 | `text` / `table` |
| `section_path` | list[str] | 否 | ≤4 层，每层 ≤40 字符 |
| `clause` | str | 否 | 如 `第十二条`，≤40 字符 |
| `page_start` | int | 否 | 块页码（既有 page 仍写 chunk.page） |
| `sheet` | str | 否 | Excel 工作表名，≤40 字符 |
| `table_title` | str | 否 | 表标题行，≤40 字符（检测侧 ≤30） |
| `table_header` | str | 否 | 源表表头行（首个含 " \| " 的行，单元格 " \| " 连接），≤200 字符 |
| `table_unit` | str | 否 | 单位行，≤120 字符 |
| `row_start` | int | 否 | 数据行 1-based 起点（不含表头/单位）；单元格拆分可重复 |
| `row_end` | int | 否 | 数据行 1-based 终点（含）；单元格拆分可等于 row_start |
| `cell_part` | int | 否 | 同一原始行被拆成多个子行时的 1-based 序号；仅拆分时写 |
| `char_start` | int | 是 | **包络起点**：块内最小源偏移（含标题/表头/单位，若在块内）；对正文即连续切片起点 |
| `char_end` | int | 是 | **包络终点**：块内最大源偏移（不含） |
| `data_char_start` | int | 表格行组 | 首条数据行在块内的起点（不含重复表头） |
| `data_char_end` | int | 表格行组 | 末条数据行在块内的终点（不含） |
| `header_char_start` | int | 表格行组 | 表头行源起点 |
| `header_char_end` | int | 表格行组 | 表头行源终点 |
| `title_char_start` | int | 可选 | 标题行源起点；无标题省略 |
| `title_char_end` | int | 可选 | 标题行源终点 |
| `unit_char_start` | int | 可选 | 单位行源起点；无单位省略 |
| `unit_char_end` | int | 可选 | 单位行源终点 |
| `char_exact` | bool | 是 | `block_text[char_start:char_end].strip() == chunk.text`；正文切片=True；行组重复表头=False；合并块=False |
| `fragment_spans` | list[[int,int]] | 否 | 合并块记录片段源 span；≤8 对，超出截断并 warning |
| `warnings` | list[str] | 否 | 错误码：`protected_token_hard_cut`/`cell_split`/`single_cell_split`/`header_truncated`/`cell_sep_escaped`/`table_plan_uncertain`/`fragments_truncated`/`anchor_truncated`；去重、最多 3 条 |

**char 语义（P0-4 方案 A，强制）**：

1. 所有 `*_char_*` 偏移相对 `block["text"]` 原串（未 strip）；`chunk.text` 是 strip 后文本，故正文校验用 `block_text[char_start:char_end].strip() == chunk.text`。
2. 正文块：`char_exact=True`；`char_start/char_end` 是该正文连续切片的真实起止。
3. 表格行组：`chunk.text` 是 `title? / header / unit? / data...` 的**合成文本**，表头/单位/标题可能来自源中其他位置；**不得**用单一 `[char_start,char_end)` 还原行组文本。`data_char_*` 定位数据行，`header_char_*`/`title_char_*` 定位源行；`char_exact` 仅在该组恰好是源连续子串时为 True（通常只有第 1 组）。
4. 合并块：插入 `"\n"` 后 `char_exact=False`，`char_start=首片.start`、`char_end=末片.end`；`fragment_spans` 记录每片（≤8），超出置 `fragments_truncated`。
5. `warnings` 落点：`Piece.warning`/`TablePiece.warnings`/`_Draft.warnings` 在 `_to_chunk` 汇总，禁止丢弃。
6. 序列化硬上限：`_finalize_anchor(anchor)` 先按上表 cap 截断，再做 UTF-8 JSON 序列化校验；>2048B 时按 `table_header → table_unit → table_title → source_uri → title → sheet → section_path` 顺序折半截断，并加入 `anchor_truncated`（最多 3 条，占末位）。实测典型 p95=742B，合成上限 2,566B → 1,976B。

### 3.3 示例

正文条款块：

```json
{
  "title": "证券公司监督管理条例",
  "source_uri": "upload://0f6…",
  "format": "docx",
  "strategy_version": 2,
  "context_version": 1,
  "block_index": 7,
  "block_kind": "text",
  "section_path": ["第三章 业务规则", "第二节 客户管理"],
  "clause": "第十二条",
  "page_start": null,
  "char_start": 1280,
  "char_end": 1633,
  "char_exact": true,
  "warnings": []
}
```

表格行组（第 2 组，表头重复，非连续切片）：

```json
{
  "title": "2024年年度报告",
  "source_uri": "upload://8ad…",
  "format": "csv",
  "strategy_version": 2,
  "context_version": 1,
  "block_index": 0,
  "block_kind": "table",
  "section_path": ["合并资产负债表"],
  "clause": null,
  "table_title": null,
  "table_header": "科目 | 2024年 | 2023年",
  "table_unit": "单位：人民币元",
  "row_start": 41,
  "row_end": 80,
  "char_start": 5120,
  "char_end": 9876,
  "data_char_start": 5210,
  "data_char_end": 9876,
  "header_char_start": 5120,
  "header_char_end": 5198,
  "title_char_start": null,
  "title_char_end": null,
  "unit_char_start": 5199,
  "unit_char_end": 5209,
  "char_exact": false,
  "warnings": []
}
```

### 3.4 容量估算

- 代表性 240 条 anchor：p50=680B、p95=742B、p99=742B、max=772B；字段 cap 后的理论合成最大 2,566B 由 `_finalize_anchor` 压到 1,976B（≤2048B 硬上限）。
- 契约门：p95 ≤900B、单条 ≤2048B。17K chunks 新增约 3-4 MB；36K chunks 约 7-9 MB；SQLite `anchor TEXT` 可承受。
- 前缀运行期重建，不落库，不增加存储。

## 4. 模块设计

### 4.1 `types.py`（修改）

- 仅扩展 `ChunkPolicy` 上述 7 个字段（max_tokens/table_max_tokens/table_max_rows/token_safety/chars_per_token/structure_enable/context_prefix_enable），默认值必须保证既有测试通过。
- `Chunk`/`Document`/`Citation` 结构不变。

### 4.2 `config.py`（修改）

- `Settings` 新增：`chunk_max_tokens: int = 1024`、`chunk_table_max_tokens: int = 1500`、`chunk_table_max_rows: int = 40`、`chunk_token_safety: float = 0.85`、`chunk_chars_per_token: float = 1.0`、`chunk_structure_enable: bool = True`、`chunk_context_prefix_enable: bool = True`。
- 加入 `_INT_FIELDS` / `_FLOAT_FIELDS` / `_BOOL_FIELDS`。
- `__post_init__` 校验（错误信息带 `FINRAG_` 变量名）：
  - `chunk_max_tokens >= 64`；`chunk_table_max_tokens >= 64`。
  - `chunk_context_prefix_enable=True` 时，`chunk_max_tokens * chunk_chars_per_token >= 164` 且 `chunk_table_max_tokens * chunk_chars_per_token >= 164`（P1-1）。
  - `1 <= chunk_table_max_rows <= 10000`；`0.5 <= chunk_token_safety <= 1.0`；`0.5 <= chunk_chars_per_token <= 4.0`。
  - `chunk_overlap <= chunk_size // 2`（size>1；默认 120≤400、200/40 均满足）。
- `.env.example` 由 Agent3 追加：

```dotenv
FINRAG_CHUNK_MAX_TOKENS=1024
FINRAG_CHUNK_TABLE_MAX_TOKENS=1500
FINRAG_CHUNK_TABLE_MAX_ROWS=40
FINRAG_CHUNK_TOKEN_SAFETY=0.85
FINRAG_CHUNK_CHARS_PER_TOKEN=1.0
FINRAG_CHUNK_STRUCTURE_ENABLE=true
FINRAG_CHUNK_CONTEXT_PREFIX_ENABLE=true
```

### 4.3 `core/ingest/tokens.py`（新增）

```python
from __future__ import annotations

import math
import string

_ASCII_ALNUM = string.ascii_letters + string.digits
_WS = " \t\r\n\v\f"
_DELETE_ALNUM = str.maketrans("", "", _ASCII_ALNUM)
_DELETE_WS = str.maketrans("", "", _WS)
PREFIX_RESERVE_CHARS = 100


def estimate_tokens(text: str) -> int:
    """保守上界：非 ASCII 1 token/字符；ASCII 字母数字 ceil(n/3)；其余 ASCII ceil(n/2)。"""
    if text.isascii():
        ascii_total = len(text)
        non_ascii = 0
    else:
        ascii_total = len(text.encode("ascii", "ignore"))
        non_ascii = len(text) - ascii_total
    ascii_alnum = len(text) - len(text.translate(_DELETE_ALNUM))
    ascii_ws = len(text) - len(text.translate(_DELETE_WS))
    ascii_other = max(0, ascii_total - ascii_alnum - ascii_ws)
    return non_ascii + math.ceil(ascii_alnum / 3) + math.ceil(ascii_other / 2)


def effective_chars(max_tokens: int, *, chars_per_token: float = 1.0,
                    safety: float = 0.85, reserve_prefix_chars: int = 0,
                    floor: int = 64) -> int:
    budget = int(max_tokens * chars_per_token * safety)
    if reserve_prefix_chars:
        floor = 0
        budget = min(budget, int(max_tokens * chars_per_token) - reserve_prefix_chars)
    return max(floor, budget)
```

- 复杂度：O(n)，两到三次 C 层 `translate`/`encode`；实测 10.9MB 全文约 0.09s。
- 禁止 `re.findall` 三遍历方案（10.9MB 需 3.5s）。
- 单元测试：空串 0；`"中"*100`=100；`"a1"*30`=20；T-TOK-02 默认 `effective_chars(1024)=870`、带预留仍 870；T-TOK-04 `max_tokens=100` + 前缀预留抛/校验失败（不得返回 64）。

### 4.4 `core/ingest/headings.py`（新增）

```python
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

MAX_HEADING_CHARS = 60
SECTION_MAX_DEPTH = 4
SECTION_MAX_CHARS = 40
CLAUSE_MAX_CHARS = 40

_HEADING_RULES: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"^第[一二三四五六七八九十百千零〇0-9]+编"), 1),
    (re.compile(r"^第[一二三四五六七八九十百千零〇0-9]+章"), 2),
    (re.compile(r"^第[一二三四五六七八九十百千零〇0-9]+节"), 3),
    (re.compile(r"^[一二三四五六七八九十]+、"), 3),
    (re.compile(r"^（[一二三四五六七八九十]+）"), 4),
    (re.compile(r"^\([一二三四五六七八九十]+\)"), 4),
    (re.compile(r"^\d+(?:\.\d+){1,3}\s+"), 4),
    (re.compile(r"^(?:PART|ITEM|ARTICLE|SECTION)\s+[IVXLC0-9]+", re.IGNORECASE), 2),
)
_CLAUSE_RE = re.compile(
    r"^第[一二三四五六七八九十百千零〇0-9]+条(?:之[一二三四五六七八九十]+)?"
)
_MD_RE = re.compile(r"^(#{1,6})\s+(\S.*)$")
# P0-3：点线/省略号/中间点，或制表符/连续空白 + 页码
_TOC_RE = re.compile(r"(?:\.{3,}|…{2,}|·{3,}|\t|\s{2,})\s*\d+\s*$")
_TOC_MARKER_RE = re.compile(r"^目\s*录$")
_UNIT_SUFFIX_RE = re.compile(r"^(?:亿元|万元|千元|百万元|元|%|％|股|人|家|项)")


@dataclass(frozen=True)
class Heading:
    text: str
    level: int
    is_clause: bool = False


@dataclass(frozen=True)
class SectionSpan:
    text: str
    char_start: int
    char_end: int
    section_path: tuple[str, ...]
    clause: str | None


def normalize_heading(text: str) -> str:
    return " ".join(text.split())[:SECTION_MAX_CHARS]


def is_toc_paragraph(style_name: str | None, text: str) -> bool:
    """DOCX/HTML 解析器共用：toc* 样式、目录标题、点线/制表符页码行。"""
    if style_name and style_name.lower().startswith("toc"):
        return True
    s = text.strip()
    return bool(_TOC_MARKER_RE.match(s) or _TOC_RE.search(s))


def detect_heading(line: str) -> Heading | None:
    s = line.strip()
    if not s or " | " in s:
        return None
    if _TOC_MARKER_RE.match(s) or _TOC_RE.search(s):
        return None
    if s.startswith(("- ", "•", "·", "－ ")):
        return None
    # P0-3：clause 判断必须前移；长条款/含句号的条款也要识别
    clause = _CLAUSE_RE.match(s)
    if clause:
        return Heading(clause.group(0)[:CLAUSE_MAX_CHARS], 0, is_clause=True)
    if len(s) > MAX_HEADING_CHARS or "。" in s:
        return None
    if s.endswith(("，", ",", "、", "；", ";", "：", ":")):
        return None
    digits = sum(ch.isdigit() for ch in s)
    if digits and digits / len(s) > 0.6:
        return None
    md = _MD_RE.match(s)
    if md:
        return Heading(normalize_heading(md.group(2)), len(md.group(1)))
    for pattern, level in _HEADING_RULES:
        m = pattern.match(s)
        if not m:
            continue
        rest = s[m.end():].strip()
        if rest and _UNIT_SUFFIX_RE.match(rest):
            return None
        return Heading(normalize_heading(s), level)
    return None


def split_sections(text: str, *, seed_path: Sequence[str] = (),
                   seed_clause: str | None = None,
                   enabled: bool = True) -> list[SectionSpan]:
    if not enabled:
        return [SectionSpan(text, 0, len(text),
                            tuple(seed_path[-SECTION_MAX_DEPTH:]), seed_clause)]
    spans: list[SectionSpan] = []
    path = [normalize_heading(p) for p in seed_path if p][-SECTION_MAX_DEPTH:]
    clause = seed_clause[:CLAUSE_MAX_CHARS] if seed_clause else None
    start = 0
    offset = 0
    for raw in text.splitlines(keepends=True):
        heading = detect_heading(raw)
        boundary = heading is not None
        if boundary and offset > start:
            spans.append(SectionSpan(text[start:offset], start, offset,
                                     tuple(path), clause))
            start = offset
        if heading is not None:
            if heading.is_clause:
                clause = heading.text[:CLAUSE_MAX_CHARS]
            else:
                path = path[: max(heading.level - 1, 0)] + [heading.text]
                path = path[-SECTION_MAX_DEPTH:]
                clause = None
        offset += len(raw)
    if start < len(text) or not spans:
        spans.append(SectionSpan(text[start:], start, len(text),
                                 tuple(path), clause))
    return spans
```

- **TOC 处理**：`detect_heading` 识别制表符/连续空格页码并拒绝；DOCX 解析器必须同时按 `toc*` 样式跳过整段，并在遇到 `目 录` 后进入 TOC 区域，直到第一个“正文标题”（`detect_heading` 命中且非 clause、非 TOC 行）才退出（§4.9）。
- **条款优先**：`_CLAUSE_RE` 在长度/句号拒绝之前；只把前缀 `第X条` 作为 clause，不要求整段 ≤60 字。实测审核规则 DOCX 58/58（其中 36 条 >60 字）；交易规则 DOCX 无条款行（0/0），不能作为条款召回样本。
- **seed**：`seed_path`/`seed_clause` 来自上一 block 的 running 状态；块内新标题按层级截断，clause 在新标题处清空。
- **覆盖率口径**：`section_path` 非空只是“路径非空”；语料门还要统计“路径正确”（不含 `toc*`/目录标记、样例路径符合预期）。
- 复杂度：`splitlines(keepends=True)` 单次分配；正则仅对短行执行，O(n)。

### 4.5 `core/ingest/windows.py`（新增，P0-1 重写）

```python
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass

_BOUNDARY_RE = re.compile(r"[。！？；\n.!?;]")
_PROTECTED_RE = re.compile(
    r"(?:"
    r"\d{4}\s*[-/年.]\s*\d{1,2}(?:\s*[-/月.]\s*\d{1,2}\s*日?)?"
    r"|[¥￥$]\s?[-+]?\d[\d,]*(?:\.\d+)?"
    r"|[-+−–]?\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    r"|[-+−–]?\d+(?:\.\d+)?\s*(?:%|％|个百分点|亿元|万元|千元|百万元|元|美元|港元|股|人|家|项)"
    r"|[-+−–]?\d+\.\d+"
    r"|(?:19|20)\d{2}"
    r")"
)
# 宽泛预过滤字符类：是 _PROTECTED_RE 所有 token 字符的超集
_TOKEN_CHARS = frozenset(
    "0123456789¥￥$+-−–,.\t\r\n %％/年月日股人家项元美港百千万亿个分点"
)
_BROAD_RE = re.compile(
    r"[0-9¥￥$+\-\u2212\u2013\u2014]"
    r"[0-9¥￥$+\-\u2212\u2013\u2014,.\s%％/年月日"
    r"股人家项元美港百千万亿个分点]*"
)
_HARD_CUT_WARNING = "protected_token_hard_cut"


@dataclass(frozen=True)
class Piece:
    text: str
    char_start: int
    char_end: int
    warning: tuple[str, ...] = ()


def _token_span_containing(text: str, pos: int, *, cap: int):
    """切点 pos 落在受保护 token 内部时返回 (s,e)，否则 None。

    只在 pos±64 邻域跑宽泛预过滤；候选触及邻域边界时按 cap 向外扩展（≤10 次）；
    精确 _PROTECTED_RE 只对候选子串执行，避免全量扫描。
    """
    n = len(text)
    if pos <= 0 or pos >= n:
        return None
    if text[pos - 1] not in _TOKEN_CHARS and text[pos] not in _TOKEN_CHARS:
        return None
    lo, hi = max(0, pos - 64), min(n, pos + 64)
    for _ in range(10):
        expanded = False
        for m in _BROAD_RE.finditer(text, lo, hi):
            s, e = m.span()
            if s < pos < e:
                if s == lo and lo > 0 and text[lo - 1] in _TOKEN_CHARS:
                    lo = max(0, lo - cap)
                    expanded = True
                    break
                if e == hi and hi < n and text[hi] in _TOKEN_CHARS:
                    hi = min(n, hi + cap)
                    expanded = True
                    break
                for pm in _PROTECTED_RE.finditer(text, s, e):
                    ps, pe = pm.span()
                    if ps < pos < pe:
                        return ps, pe
                return None
            if s >= pos:
                return None
        if not expanded:
            return None
    return None


def split_windows(text: str, *, size: int, overlap: int,
                  base_offset: int = 0) -> list[Piece]:
    size = max(size, 1)
    overlap = max(0, min(overlap, size // 2))
    n = len(text)
    if n <= size:
        lead = len(text) - len(text.lstrip())
        trail = len(text) - len(text.rstrip())
        return [Piece(text.strip(), base_offset + lead,
                      base_offset + n - trail)] if text.strip() else []
    pieces: list[Piece] = []
    start = 0
    while start < n:
        end = min(start + size, n)
        warnings: list[str] = []
        if end < n:
            # 句读回退：只扫描当前窗口尾部 40%；deque(maxlen=1) 在 C 层消费迭代器
            last = deque(_BOUNDARY_RE.finditer(text, start + int(size * 0.6), end),
                         maxlen=1)
            if last:
                end = last[0].end()
            span = _token_span_containing(text, end, cap=size)
            if span is not None and span[0] < end:
                if span[0] > start:
                    end = span[0]
                else:
                    warnings.append(_HARD_CUT_WARNING)
            if end <= start:
                end = min(start + size, n)
        piece = text[start:end]
        lead = len(piece) - len(piece.lstrip())
        trail = len(piece) - len(piece.rstrip())
        if piece.strip():
            pieces.append(Piece(piece.strip(), base_offset + start + lead,
                                base_offset + end - trail, tuple(warnings)))
        if end >= n:
            break
        nxt = max(end - overlap, start + 1)
        span = _token_span_containing(text, nxt, cap=size)
        if span is not None:
            nxt = span[1] if span[1] < end else end
        if nxt <= start:
            nxt = end
        start = nxt
    return pieces
```

实现约束：

- **禁止** `protected_spans(text)` 全量列表；禁止每窗口 `for s, e in spans` 扫描（Agent1 实测该写法 10.9MB 全量约 97.8s/489.1s）。
- 句读回退只对当前窗口 `[start+0.6*size, end)` 执行 `finditer`；`deque(maxlen=1)` 保留最后一个边界，内存 O(1)。
- 数字守卫只检查两个切点（本块 `end`、下一块 `nxt`），每次 ±64 邻域 + 最多 10 次扩展；精确正则只跑候选子串。
- `overlap` 限制为 `size//2`，保证窗口前进至少 `size/2`；`size=1` 时 overlap=0。
- 硬上限：`end - start <= size`；`_token_span_containing` 的扩展不得使块超上限（`end` 只回退到 token 起点，不前进到 token 终点）。
- 病态超长 token：回退起点 ≤ start 时硬切并追加 `protected_token_hard_cut`；warning 必须进入最终 anchor（§4.8）。
- 兼容：旧 `"第一句话。"*200, size=200/overlap=40` 仍 ≤200；`test_protocols` 的 200/40 行为不变。

**复杂度证明（必须写进代码注释）**：

- 设窗口数 `W`。因 `overlap <= size/2`，每次前进至少 `size/2`，故 `W <= 2n/size + 1`。
- 每次窗口句读扫描长度 ≤ `size`，总 O(W·size)=O(n)。
- 每次切点邻域初查 128 字符；扩展最多 10 次、每次 ≤ `cap=size`，单次 O(128+10·size)，总 O(n·(128+10·size)/size)=O(n)（size≥1；size=1 时邻域常数）。
- 精确正则只对邻域候选（≤128+10·size）执行，不随全文增长。
- 最坏情况：`size` 极大且 `overlap=0` 时仍 O(n)；`size=1` 时 W=n，每步常数 → O(n)。无 O(n²)。

### 4.6 `core/ingest/tables.py`（新增，P0-4 契约）

```python
from __future__ import annotations

import re
from dataclasses import dataclass

_UNIT_LINE_RE = re.compile(
    r"^[（(]?\s*(?:单位|金額單位|金额单位)\s*[:：]?\s*"
    r"(?:人民币|港币|美元)?\s*(?:元|万元|亿元|千元|百万元|美元|港元|%|％)?\s*[）)]?$"
)
_TITLE_ROW_MAX_CHARS = 30


@dataclass(frozen=True)
class TablePlan:
    lines: list[str]
    title: str | None
    header: str | None
    unit: str | None
    data_start: int
    rows: list[str]
    row_offsets: list[tuple[int, int]]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class TablePiece:
    text: str
    row_start: int
    row_end: int
    char_start: int
    char_end: int
    data_char_start: int
    data_char_end: int
    header_char_start: int
    header_char_end: int
    title_char_start: int | None
    title_char_end: int | None
    unit_char_start: int | None
    unit_char_end: int | None
    char_exact: bool
    cell_part: int | None
    warnings: tuple[str, ...]


def plan_table(text: str) -> TablePlan | None: ...

def split_table(text: str, *, max_rows: int, max_chars: int) -> list[TablePiece]: ...
```

规则：

1. 行：`text.split("\n")` 保留原始行及偏移；空行跳过但不参与数据行计数。
2. 表头：前 5 个非空行中第一个含 `" | "` 的行；否则返回 None（单列表格走 windows 兜底，anchor 不写表头）。
3. 标题：表头之前、无 `" | "`、长度 ≤30 的 1 行；写入 `table_title`。
4. 单位：表头之前或紧随表头的 1-2 行中匹配 `_UNIT_LINE_RE` 的行；不参与数据行计数。
5. 快速路径：`len(text) <= max_chars` → 返回单块 `text` 原样（不 strip/不拼行）；`max_rows` 只在必须切分时生效（P2-3）。880 字符测试表因此仍为 1 块。
6. 行组：贪心累计 `len(title)+len(header)+len(unit)+Σ(len(row)+1)`；每块 ≤ `max_chars` 且 ≤ `max_rows` 数据行；输出顺序固定 `title? / header / unit? / data...`（**标题行可选前置，表头不是首行也可以**，P1-10）。
7. 单行超限：`cells = row.split(" | ")`；首列为 `label`；其余单元格按顺序装入子行；每个子行输出 `label | c1 | c2 ...`；同一原始行被拆成 k 块时 `row_start=row_end=该行`、`cell_part=1..k`、warning=`cell_split`；超出预算的单个单元格用 `windows.split_windows(cell, size=max_chars-overhead, overlap=0)` 切，每片重复 label/header/unit。属性定义：按 `(row, cell_part)` 排序拼接可还原源数据行（P1-9）。
8. 表头/单位 + 标题开销 > 60% 预算：在 `plan_table` 阶段对**整表统一**把每个表头单元格截到 12 字符 + `…`（只算一次，各块一致），warning=`header_truncated`；不得逐块不同截断（P2-6）。
9. anchor span：
   - `header_char_*` 表头行源偏移；`title_char_*` 标题行源偏移；`data_char_*` 本组首/末数据行源偏移（不含重复表头）；
   - `char_start = min(title_start, unit_start, header_start, data_start)`（存在者），`char_end = 末数据行 end`；
   - `char_exact = (text[char_start:char_end].strip() == piece.text)`；行组重复表头通常 False，第 1 组可能 True；
   - `chunk.text` 若含重复表头/标题/单位，即为合成文本；**禁止**宣称 `chunk.text == source[char_start:char_end]`（除非 `char_exact=True`）。
10. 永不把表格块与非表格块合并。
11. `" | "` 转义：`table_text` 在拼接前把单元格内部的 ASCII `|` 替换为全角 `｜`（U+FF5C），避免 `row.split(" | ")` 错列；该替换是单向归一化，简单表格不受影响；仅当发生替换时 `plan_table` 加 warning=`cell_sep_escaped`（P2-5）。
12. 表头/单位/标题启发式无把握（例如表头前有说明文字、多行表头、单位在表内）时，返回 `table_plan_uncertain` warning，并由 chunker 回退窗口（P2-4）。

复杂度：O(行数 + 总字符)；用累计长度，禁止每加一行 join 全部行。

`common.py` 修改：

```python
def table_text(rows) -> str:
    lines: list[str] = []
    for row in rows:
        cells = []
        for cell in row:
            value = "" if cell is None else str(cell)
            value = re.sub(r"\s*[\r\n]+\s*", " ", value).strip()
            value = value.replace("|", "｜")
            cells.append(value)
        if any(cells):
            lines.append(" | ".join(cells))
    return "\n".join(lines)
```

- 只归一化单元格内换行/tab 与 ASCII 管道符，不改变 `" | "` 行连接；既有 CSV/HTML 断言不受影响。

### 4.7 `core/ingest/context.py`（新增，P0-5 运行期开关）

```python
from __future__ import annotations

import re

from finrag_saturn.types import Chunk

PREFIX_MAX_CHARS = 100
_BRACKET_NO_RE = re.compile(r"\[(\d+)\]")


def _sanitize(text: str) -> str:
    """防止来源文本中的 [n] 被模型误认为引用编号。"""
    return _BRACKET_NO_RE.sub(r"（\1）", text)


def prefix_for(chunk: Chunk, *, prefix_enabled: bool = True) -> str:
    """仅当 prefix_enabled 且 strategy_version>=2 且 anchor.context_version==1 时返回前缀。"""


def index_text(chunk: Chunk, *, prefix_enabled: bool = True) -> str:
    """embedding/BM25 共用：有前缀时 '【前缀】\\n' + chunk.text，否则 chunk.text。"""


def prompt_suffix(chunk: Chunk, *, prefix_enabled: bool = True) -> str:
    """提示词来源行：有前缀时 '\\n【来源】' + 前缀，否则空串。"""
```

前缀内容与截断：

```
正文: 【{title}｜{section_path 用 ' › ' 连接}｜{clause}】
表格: 【{title}｜{section_path}｜表头:{header_prefix}｜单位:{unit_prefix}｜行 {a}-{b}】
```

- 组装优先级：title(≤40) → section_path(总长≤40，从最深一层开始丢弃) → clause(≤20) → 表格描述(≤60)。
- 表格表头只取前 40 字符 + `…`（若原长 >40）；单位只取前 20 字符 + `…`；总前缀 ≤100（P1-3）。**anchor.table_header 仍可 200 字符**，仅前缀视图截断。
- 总长超 100：依次丢弃最深 section、截断表格描述、clause 截到 8 字、title 截到 20 字；仍超则硬截 100，切点回退到数字 token 起点。
- **运行期判定（P0-5）**：`prefix_enabled=False` 时无条件返回空串/原文，**即使 anchor 有 context_version=1**；单纯改 anchor 不是运行期开关。
- 前缀是纯函数：只读 `chunk.anchor`/`chunk.section` + 入参；`HybridIndex._load()` 重载后重建结果一致。
- 来源行先 `_sanitize` 再拼入，避免 `[1]` 形态干扰引用编号（P2-11）。

BM25 影响与回滚结论：

- 前缀使文档长度增加 ≤100 token；`avgdl` 略增、公共标题词 IDF 略降；RRF 融合代码不变。
- `FINRAG_CHUNK_CONTEXT_PREFIX_ENABLE=false` 时：**新查询、新接入的索引文本与提示词**退回原文；已持久化的向量不会自动退回原文（见 §7.4），如需完全回滚必须重建向量。

### 4.8 `core/ingest/chunkers.py`（重构，保留类名/签名）

保留 `_BOUNDARY_CHARS`（从 windows 导入或委托）、`_split_text`（改为调用 `windows.split_windows` 的薄封装）、`FixedWindowChunker.__init__(policy=None)`、`chunk(doc, *, policy=None)`、`SemanticChunker`（继续 NotImplementedError）。

新增内部：

```python
@dataclass
class _Draft:
    text: str
    page: int | None
    section: str | None
    section_path: tuple[str, ...]
    clause: str | None
    is_table: bool
    block_index: int
    char_start: int
    char_end: int
    char_exact: bool = True
    fragment_spans: list[tuple[int, int]] | None = None
    sheet: str | None = None
    table_title: str | None = None
    table_header: str | None = None
    table_unit: str | None = None
    row_start: int | None = None
    row_end: int | None = None
    cell_part: int | None = None
    warnings: tuple[str, ...] = ()
```

`chunk` 伪代码（**文档级 running 状态**）：

```
p = policy or self.policy
prefix_reserve = PREFIX_RESERVE_CHARS if p.context_prefix_enable else 0
window = min(p.size, effective_chars(p.max_tokens, ..., reserve=prefix_reserve))
if window <= 0: raise ValueError("effective_chars<=0; increase max_tokens")
table_budget = effective_chars(p.table_max_tokens, ..., reserve=prefix_reserve)
blocks = doc.meta.get("blocks") or fallback_single_block(doc)
drafts: list[_Draft] = []
running_path: tuple[str, ...] = ()
running_clause: str | None = None
for block_index, block in enumerate(blocks):
    text = str(block.get("text") or "")
    if not text.strip(): continue
    block_path = tuple(block.get("section_path") or
                       ([block["section"]] if block.get("section") else ()))
    seed_path = block_path or running_path          # 解析器路径优先；PDF 页块为空时继承
    seed_clause = block.get("clause") or running_clause
    if block.get("is_table"):
        drafts += _table_drafts(text, block_index, block, seed_path, p, table_budget)
        # 表格不改变 running_path/running_clause
    else:
        new_drafts, last_path, last_clause = _text_drafts(
            text, block_index, block, seed_path, seed_clause, p, window)
        drafts += new_drafts
        running_path, running_clause = last_path, last_clause
return [_to_chunk(d, doc, seq) for seq, d in enumerate(_merge_fragments(drafts, p))]
```

`_text_drafts`：

```
spans = split_sections(text, seed_path=seed_path, seed_clause=seed_clause,
                       enabled=p.structure_enable)
if not spans:
    spans = [SectionSpan(text, 0, len(text), seed_path, seed_clause)]
for span in spans:
    cleaned = span.text.strip()
    if not cleaned: continue
    lead = len(span.text) - len(span.text.lstrip())
    if len(cleaned) <= window:
        drafts.append(draft(cleaned, char_start=span.char_start+lead,
                            char_end=span.char_end, char_exact=True))
    else:
        for piece in split_windows(cleaned, size=window, overlap=p.overlap,
                                   base_offset=span.char_start + lead):
            drafts.append(draft(piece, path=span.section_path, clause=span.clause))
return drafts, spans[-1].section_path, spans[-1].clause
```

- **续接规则（P0-2）**：`running_path/running_clause` 只在本 `chunk()` 内维护；每次调用开头重置。PDF 每页 block 无 `section_path` 时继承上一页末尾路径；页内新标题按层级截断。两页继承用例：page1 末“第三章 业务规则”，page2 无标题 → page2 首 chunk `section_path=["第三章 业务规则"]`（实测通过）。
- **`d.section`（P1-5）**：`d.section = span.section_path[-1] if span.section_path else block.get("section")`；表格块 `d.section = block.get("section") or block.get("sheet")`。这样 `tests/test_protocols.py:69` 的块 section="一" 仍为 "一"。
- **`draft()` 辅助约定**：入参为 `str` 或 `Piece`/`TablePiece`（含 `text/char_start/char_end/warnings`）；其余字段从 `block`、当前 span 与默认值补齐。伪代码中的 `draft(piece, ...)` 即用 Piece 自带 span，`draft(cleaned, ...)` 用显式传入 span。

`_table_drafts`：

```
if not p.keep_table_whole:                 # 应急回退：旧窗口行为（P1-6）
    pieces = split_windows(text, size=p.size, overlap=p.overlap, base_offset=0)
    # anchor 不写表头字段，char_exact 按正文规则
    return [draft(piece, block, is_table=True, char_exact=True)]
plan = plan_table(text)
if plan is None or plan.header is None:
    pieces = split_windows(text, size=table_budget, overlap=0, base_offset=0)
    warnings += ("table_plan_uncertain",) if plan is None else ()
    return [draft(piece, block, is_table=True, char_exact=True, warnings=...)]
return [draft(piece, block, is_table=True, ...) for piece in
        split_table(text, max_rows=p.table_max_rows, max_chars=table_budget)]
```

`_merge_fragments`（P0-4/P1-2）：

```
merged = []
for d in drafts:
    can = (len(d.text) < p.min_chunk_chars and merged
           and not d.is_table and not merged[-1].is_table
           and d.page == merged[-1].page
           and d.section_path == merged[-1].section_path
           and d.clause == merged[-1].clause
           and len(merged[-1].text) + 1 + len(d.text) <= merge_cap)
    if can:
        prev = merged[-1]
        spans = prev.fragment_spans or [(prev.char_start, prev.char_end)]
        spans = (spans + [(d.char_start, d.char_end)])[:8]
        prev.text += "\n" + d.text
        prev.char_end = d.char_end
        prev.char_exact = False
        prev.fragment_spans = spans
        if len(spans) == 8 and ...: prev.warnings += ("fragments_truncated",)
        prev.warnings = tuple(dict.fromkeys(prev.warnings + d.warnings))[:3]
        continue
    merged.append(d)
```

`_to_chunk`（anchor 落点，P1-2/P0-4）：

```python
anchor = {
  "title": _cap(doc.title, 80), "source_uri": _cap(doc.source_uri, 200),
  "format": doc.format, "strategy_version": 2,
  "block_index": d.block_index,
  "block_kind": "table" if d.is_table else "text",
  "section_path": [_cap(x, 40) for x in d.section_path[:4]],
  "clause": _cap(d.clause, 40),
  "page_start": d.page,
  "char_start": d.char_start, "char_end": d.char_end,
  "char_exact": d.char_exact,
}
# 表格字段仅 is_table 且存在时写入：
# sheet/table_title/table_header/table_unit/row_start/row_end/cell_part
# data_char_*/header_char_*/title_char_*/unit_char_* 由 TablePiece 透传
if d.fragment_spans:
    anchor["fragment_spans"] = [[s, e] for s, e in d.fragment_spans]
if p.context_prefix_enable:
    anchor["context_version"] = 1
if d.warnings:
    anchor["warnings"] = list(dict.fromkeys(d.warnings))[:3]
anchor = _finalize_anchor(anchor)   # 字段 cap + 2048B 序列化上限 + anchor_truncated
chunk.section = d.section
```

- `chunk.text` 保持切片原文；表格块 = 合成行组文本（重复表头/单位/标题）。
- seq 按最终 drafts 顺序全局递增；`char_exact`/`warnings` 必须写入 anchor。
- 旧 fallback（无 blocks）保留：由 `doc.meta["text"]` 构造单块。
- **异步独立性**：上述 running 变量为 `chunk()` 局部变量；**禁止**存 `self._running_path`。`IngestRunner` 串行处理多文档时，第二篇文档首个 block 不得继承第一篇路径（T-CHK-09）。

### 4.9 `common.py` 与解析器（必要修改）

| 文件 | 修改 |
|---|---|
| `adapters/parsers/common.py` | `make_block(..., section_path: Sequence[str] | None = None, clause: str | None = None)`，仅非空时写键；`table_text` 归一化单元格换行并把单元格内 `|` 转 `｜`（§4.6） |
| `adapters/parsers/docx.py` | 维护标题栈（`Heading 1..9`/`标题 1..9`）；**跳过 `toc*` 样式、`目 录` 及后续 TOC 行，直到首个正文标题**；`_is_heading` 的全 run 加粗兜底只在 TOC 区域外启用；条款行写 `clause`；表格按文档顺序（`document.element.body.iterchildren()` 或段落/表格游标）输出，不统一追加末尾；表格块继承当前 `section_path`（P2-7）；标题文本作为块首行保留 |
| `adapters/parsers/html.py` | `_HtmlTextExtractor` 捕获 h1-h6：进入标题前 `flush_text()`，标题文本写入新正文缓冲并压入标题栈；正文/表格块写 `section_path`；表格继续 `table_text`/`" | "` |
| `adapters/parsers/csv.py` | 不改逻辑；仅受 `table_text` 归一化影响 |
| `adapters/parsers/excel.py` | 每个 sheet 块写 `section_path=[sheet.title]`、`section=sheet.title` |
| `adapters/parsers/pdf.py` | 不改解析；块级标题识别与跨页继承交给 chunker 内 `split_sections` + running_path |
| `adapters/parsers/text.py` | 不变 |

约束：解析器只增加小字段（每块 ≤4×40 字符），不得把表行数组写入 `documents.meta`；`test_ingest.py` 对 CSV/HTML 的既有断言必须保持。DOCX TOC 区域实现必须记录跳过数量（日志/测试可观测），便于审计“30 个 TOC 行未进栈”。

### 4.10 `adapters/stores/hybrid_index.py`（修改，P0-5）

```python
from finrag_saturn.core.ingest.context import index_text

class HybridIndex:
    def __init__(self, *, store, embedder=None, prefix_enabled: bool = True):
        self._prefix_enabled = prefix_enabled
        ...

    # _add_memory
    self._bm25.add(chunk.id, index_text(chunk, prefix_enabled=self._prefix_enabled))

    # upsert
    vectors = self.embedder.embed_documents(
        [index_text(c, prefix_enabled=self._prefix_enabled) for c in chunks]
    )
```

- `_load()` 走 `_add_memory`，因此重启后 BM25 也遵守运行期开关；旧 anchor 自动退回原文。
- 向量与 BM25 使用同一 `index_text`，避免不一致。
- 直接构造 chunk（无 anchor）的测试行为不变。
- 已持久化向量：若启动时前缀开关与落库时相反，BM25/查询侧会按新开关，但**旧向量仍是旧文本的向量**；本方案不自动重建，见 §7.4。

### 4.11 `core/generation/prompts.py` + `answer.py`（修改，P0-5）

```python
def build_qa_prompt(question, hits, history=None, *, disclaimer="",
                    prefix_enabled: bool = True) -> list[ChatMessage]:
    material = "\n\n".join(
        f"[{i}] {hit.chunk.text}{prompt_suffix(hit.chunk, prefix_enabled=prefix_enabled)}"
        for i, hit in enumerate(hits, start=1)
    )
```

- `GroundedGenerator.__init__(..., prefix_enabled: bool = True)`，`generate` 传给 `build_qa_prompt`；bootstrap 注入 `settings.chunk_context_prefix_enable`。
- `[n] ` 后紧跟原文，满足 `test_generation.py` / `test_pipeline.py` 连续子串断言。
- 来源行仅当 `prefix_enabled=True` 且 `context_version==1` 时追加，格式 `\n【来源】{prefix}`；`prefix_enabled=False` 时旧 anchor=1 也不加。
- `citations.py` 不改：snippet 继续为 `chunk.text` 原文。

### 4.12 `bootstrap.py`（修改）

```python
index = HybridIndex(store=store, embedder=embedder,
                    prefix_enabled=settings.chunk_context_prefix_enable)
chunker = FixedWindowChunker(ChunkPolicy(
    size=settings.chunk_size, overlap=settings.chunk_overlap,
    max_tokens=settings.chunk_max_tokens,
    table_max_tokens=settings.chunk_table_max_tokens,
    table_max_rows=settings.chunk_table_max_rows,
    token_safety=settings.chunk_token_safety,
    chars_per_token=settings.chunk_chars_per_token,
    structure_enable=settings.chunk_structure_enable,
    context_prefix_enable=settings.chunk_context_prefix_enable,
))
generator = GroundedGenerator(..., prefix_enabled=settings.chunk_context_prefix_enable)
```

`IngestService(... policy=chunker.policy ...)` 保持原样；无新组件、无新依赖。

### 4.13 异步接入（P0-2/P0-4 的落地路径）

- `IngestService.prepare`：只写 PENDING 文档；不解析、不 chunk。
- `IngestService.process`：
  1. 状态 PARSING；若 `doc.file_id`，`storage.materialize(file_id, temp_dir)` 得到临时路径；
  2. `loaders.load(path)` → `Document` + blocks；
  3. `chunks = self.chunker.chunk(doc, policy=self.policy)`（**每次调用重置 running 状态**）；
  4. 若 `had_previous`：`indexer.delete_document(doc.id)`；
  5. `indexer.upsert(chunks)`；状态 INDEXED；失败置 FAILED 并暴露 error。
- `IngestRunner`：单 worker；`recover()` 重新入队 PENDING、FAILED 处理 PARSING/INDEXING 中断；`wait()` 仅测试。
- 路由：`/documents/async` 202 + Location；重复在途返回 deduplicated。
- 验收：`tests/test_ingest_async.py` 14 个测试全过；新增 T-INT-06 断言异步产出的 chunk anchor 含 `strategy_version=2`、`char_exact=True`（正文）或 `False`（表格行组），且 `warnings` 不超过 3 条。
- `structure_enable=False` 的异步回归：仍能 INDEXED，anchor 无 section_path（或保留解析器块级路径），不崩溃。

### 4.14 P0-6 接入前校验（阶段 2，已实施）

新文件 `core/ingest/quality.py`：

```python
@dataclass
class ChunkAudit:
    chunk_count: int
    max_tokens: int
    max_chars: int
    table_chunks: int
    tables_without_header: int
    section_coverage: float
    section_correct: float
    numeric_multiset_ok: bool
    missing_numeric: list[str]
    repeated_labels: int
    warnings: list[str]

def audit_chunks(doc, chunks, *, policy) -> ChunkAudit: ...
```

- **数值多重集统一归一化（P1-7）**：同一个函数处理源与输出：
  1. 去掉全空行；
  2. 去掉与 `anchor.table_title/table_header/table_unit` 完全相等的行；
  3. 对数据行按 `" | "` 拆列，**排除首列行标签**后对剩余单元格跑 `[-+]?\d[\d,]*(?:\.\d+)?`；
  4. 输出侧对 `cell_part` 每个子行同样排除标签；重复 label 计数 `repeated_labels`，不计入缺失；
  5. `src Counter - out Counter` 非空 → 失败；`out - src` 只来自重复表头时记 warning。
- 实测：82K CSV 源/输出各 9,922 个数字（label 列排除后），missing=0；旧口径“仅输出扣表头”会缺 2（表头 `涨跌1/涨跌2`），必须废弃。
- 回退窗口块（无 `table_header`）首列可能是正文，必须 `exclude_label=False` 统计全部单元格；否则 JPM 10-K 行中间起始窗口会假缺失 `191`。
- 调用点：`IngestService.process` 在 `chunker.chunk` 之后、提交阶段快照/删除旧切片之前；结果写入 `parsed.meta["chunk_audit"]` 与 `DOC_UPLOAD` 审计 `detail["chunk_audit"]`。
- 失败：抛 `ChunkAuditError`，`_record_parse_failure` 回滚到基准状态（通常 `indexed`），版本、标题与旧切片不动，`error_type="ChunkAuditError"` 可查。
- 真实语料复验：39 个非 PDF 文件、24,293 chunks，`numeric_failed_documents=0`、`numeric_missing_total=0`、`tables_without_header=0`。

### 4.15 P0-5 生成端预算（阶段 2，已实施）

新文件 `core/generation/budget.py`：

```python
def fit_context(hits, *, max_chars: int | None = None,
                prefix_enabled: bool = True) -> FittedContext: ...
def fit_hits(hits, *, max_chars: int | None = None,
             prefix_enabled: bool = True) -> list[RetrievalHit]: ...
def dedup_overlap(hits, texts=None) -> list[str]: ...
```

- 调用点：`QAPipeline` 在 rerank/top_k 之后、`generator.generate` 之前；`max_context_chars` 与
  `context_prefix_enabled` 从 Settings 传入。
- `GroundedGenerator` 再取一次 `fit_context` 的 `render_texts` 供提示词渲染；拒答判定使用
  裁剪后 hits，Citation/evidence 仍对应原 chunk 全文。
- 编号：裁剪后的 hits 同时传给生成与 `CitationBuilder`，保持 `[n]` 一一对应；单条超预算
  仅截断渲染文本，不复制/改写 chunk。

### 4.16 不改动清单

`Bm25Index` 分词、RRF 融合、rerank、SQLite schema、API 路由签名、UI、`documents.meta`
大结构；异步状态机与版本+1 顺序不变。`CitationBuilder` 仅改 snippet 文本清洗（n-3），
编号与引用来源结构不变。

## 5. 算法细节

### 5.1 结构切分

- 行级识别：标题层级、条款边界；TOC（点线/省略号/制表符/连续空格 + 页码）不进入标题栈。
- span 从边界行开始，到下一边界行前结束；span 文本包含标题行本身。
- `section_path` 复用解析器块级路径作为种子；块内新标题按其层级截断栈后追加；**块间 running 继承**（§4.8）。
- 条款：`第X条` 不作为路径层级，只更新 `clause`；每个条款独立 span，禁止跨条合并。
- 层级上限 4；超过的层级替换最深一层。
- 覆盖率审计：`path_nonempty = 非空路径数/span 数`；`path_correct = (非空且不含 TOC 标记且样例符合)/span 数`。

### 5.2 表格行组

- 行边界永远以换行计；单元格内换行已在 `table_text` 归一化为空格，`|` 转 `｜`。
- 表头/单位随每个行组重复；标题行（若有）也重复，顺序为 title→header→unit→data。
- 数据行不可丢失：去掉每块首部 `title/header/unit` 行后，按 `(row, cell_part)` 拼接应等于源数据行序列（属性测试）。
- 整表在表格预算内时保留整表（即使行数 > `table_max_rows`；880 字测试兼容例外）；需要切分时每行组 ≤`table_max_rows` 且 ≤`table_max_chars`；单行超限按单元格切，标签列重复。
- 数字完整性：切分只按单元格/行边界；单元格自身超预算时用数字守卫窗口 + warning。
- `char_exact`：第 1 组若恰好从表头开始且无重复，可为 True；其余组通常 False；不得把 `char_exact=False` 的块当连续源切片回放。

### 5.3 数字边界守卫（P0-1）

- 受保护 token：日期、货币、千分位、金额+单位、百分比、小数、四位数年份。
- 切点 `end` 落在 token 内部 → 回退到 token 起点；起点 ≤ start 时硬切并 `protected_token_hard_cut`。
- overlap 起点落在 token 内部 → 移到 token 终点（若 `< end`），否则取消本块 overlap。
- 邻域算法见 §4.5；**禁止**全量 span 列表。
- 实测：Apple 10-K 77,716 个 token、34,394 个切点，0 个被切；10.9MB 全量 0.43–0.55s。
- 保证：任何 ≤ 窗口长度的 token 不被切断；病态超长 token 例外且必须有 warning。

### 5.4 token 估算与预算

- 公式见 §4.3；默认 `chars_per_token=1.0`；前缀预留 100 字符。
- P1-1：前缀开启时 `floor=0`；Settings 校验 `max_tokens*chars_per_token >= 164`；T-TOK-04 覆盖。
- 模型画像（部署时通过 env 覆盖）：

| 模型 | token 上限 | MAX_TOKENS | TABLE_MAX_TOKENS | SAFETY |
|---|---|---|---|---|
| text-embedding-3-small | 8191 | 1024（默认） | 1500（默认） | 0.85 |
| bge-large-zh-v1.5 | 512 | 512 | 512 | 0.8 |
| bge-m3 | 8192 | 2048 | 4096 | 0.85 |
| Qwen3-Embedding | 32768 | 4096 | 8192 | 0.85 |

- 默认值保证既有测试与默认 800 窗口行为不变；BGE-zh 画像会把表格切得更碎，这是 512 token 模型的必要代价。

### 5.5 前缀生成

- 结构见 §4.7；总长 ≤100 字符（中文按 1 字符≈1 token）。
- 表格前缀含行区间；表头/单位只放前 40/20 字符 + `…`，避免 200 字符表头挤爆 100 字符预算。
- 前缀不进入 `chunk.text`、不进入 snippet、不入库；重载后由 anchor 重建。
- 来源行 `[n]` 清洗见 §4.7。

### 5.6 合并规则（P0-4/P1-5）

- 仅当：非表格、同 page、同 `section_path`、同 `clause`、短片段 (<min_chunk_chars)、合并后 ≤`min(size*2, narrative_budget)`。
- 条款/标题边界不同 → 不合并；表格永不合并。
- 合并更新 `text`/`char_end`，`char_exact=False`，记录 `fragment_spans`（≤8）；anchor 其余字段沿用首片段；warnings 合并去重 ≤3。

### 5.7 重叠规则

- 窗口 overlap 仅在单个超长 span（条款或章节）内部生效。
- 跨标题/跨条款不重叠；表格不重叠。
- `overlap <= size//2`；`nxt < end` 且 `nxt > start`。
- 数字 token 内的 overlap 起点移到 token 终点或取消。

### 5.8 P0-5 去重与预算（阶段 2）

- 候选按排名装入，字符预算 = 原文 + 前缀 + 定界符；至少 1 条。
- 相邻同 doc+section 的窗口重叠只在提示词渲染时裁剪；Citation 仍对应原 chunk。
- 单条超预算：复制 chunk 后按 windows 规则截断提示词文本；引用 snippet 用原文，不截断来源。

### 5.9 P0-6 校验（阶段 2）

- 在删除旧切片之前执行；指标见 §4.14。
- 数值缺失视为失败；覆盖不足/表头缺失写入审计 warning，不阻断（阈值由验收门判断）。
- 归一化必须与 §4.14 共用同一函数；不得“只扣输出表头”。

## 6. 配置项清单

| 环境变量 | 类型 | 默认 | 校验 |
|---|---|---|---|
| `FINRAG_CHUNK_SIZE` | int | 800 | 既有；≥1 |
| `FINRAG_CHUNK_OVERLAP` | int | 120 | 既有；0 ≤ overlap ≤ size//2 |
| `FINRAG_CHUNK_MAX_TOKENS` | int | 1024 | ≥64；前缀开启时 *chars_per_token ≥164 |
| `FINRAG_CHUNK_TABLE_MAX_TOKENS` | int | 1500 | ≥64；前缀开启时 *chars_per_token ≥164 |
| `FINRAG_CHUNK_TABLE_MAX_ROWS` | int | 40 | 1..10000 |
| `FINRAG_CHUNK_TOKEN_SAFETY` | float | 0.85 | 0.5..1.0 |
| `FINRAG_CHUNK_CHARS_PER_TOKEN` | float | 1.0 | 0.5..4.0 |
| `FINRAG_CHUNK_STRUCTURE_ENABLE` | bool | true | 1/true/yes/on |
| `FINRAG_CHUNK_CONTEXT_PREFIX_ENABLE` | bool | true | 1/true/yes/on |

`.env.example` 追加内容见 §4.2。回滚语义见 §7.4；`CONTEXT_PREFIX_ENABLE=false` **不是**“自动把已落库向量退回原文”。

## 7. 兼容性与迁移

### 7.1 既有测试影响（预测零断言修改）

| 测试 | 关注点 | 结论 |
|---|---|---|
| `test_protocols.py::test_chunker_window_and_overlap` | 长度 ≤200、seq、page/section/title | window=min(200,870)=200；section 种子保留；`d.section` 规则见 §4.8 |
| `test_protocols.py::test_chunker_keeps_table_whole` | 1 块、text == table | 880 ≤1275，快速路径原样返回 |
| `test_protocols.py::test_semantic_chunker_is_phase_two` | NotImplementedError | 不实现 SemanticChunker |
| `test_ingest.py` CSV/HTML | 单表格块/正文与表格存在 | `table_text` 归一化不影响简单表格；HTML 标题提取不影响断言 |
| `test_ingest_async.py`（673 行、14 测试） | 状态机、版本、chunk 数 >0、file_id、recover | chunk 数确定；版本重入后数量一致；running 状态不跨文档 |
| `test_generation.py` | `[1] 营业收入12.5亿元`、定界符顺序 | 原文紧贴 `[n] `，来源行之后追加 |
| `test_pipeline.py` | `[1]/[2] 营业收入…` | 同上 |
| `test_retrieval.py` | 直构 chunk 检索 | 无 `context_version` → 不加前缀 |
| `test_config.py` | 默认值/环境覆盖 | 新字段均有默认，不影响既有断言 |
| `test_layering.py` | core 导入约束 | 新增依赖均为 `finrag_saturn.core.*` |
| 其余 | — | 未触及 API/存储/检索接口 |

### 7.2 存量数据

- 旧 chunk 的 anchor 无 `strategy_version`/`context_version`：`context.index_text`/`prompt_suffix` 自动退回原文，不重建向量、不改变检索。
- `HybridIndex._load()` 可在不重切的情况下正常加载旧数据；BM25 遵守运行期 `prefix_enabled`。
- 不自动重切；同来源重新接入走既有 `version+1` 流程，替换该文档全部切片。

### 7.3 迁移与重索引

1. 阶段 1 上线后，新文档自动使用新策略；旧文档保持原切片与旧向量。
2. 需要升级的存量文档：重新上传/接入同一 source（同语料同 source_uri）→ 版本 +1 → 旧切片删除 → 新切片索引。
3. 非原子替换风险：现状为 `delete_document` 后 `upsert`，中途失败会丢失旧切片；本期不做原子重索引，P0-6 校验在删除前执行可降低概率；P1 再实现事务化重索引。

### 7.4 回滚（P0-5 修正）

- **配置关闭**：`CONTEXT_PREFIX_ENABLE=false` 后重启：
  - 新查询的 BM25/embedding 查询文本与提示词来源行按原文；
  - `HybridIndex._load()` 对存量 chunk 的 BM25 文本按原文重建（因为读取运行期开关）；
  - **已持久化向量不会自动退回原文**：旧向量是带前缀文本的向量；若要求 embedding 也完全回退，必须重建向量（`delete + re-embed` 或维护双向量）。本方案不自动执行。
  - 若 ingest 时已写入 `context_version=1`，运行期关闭后 `index_text`/`prompt_suffix` 必须忽略该标记（T-CTX-06）。
- **结构关闭**：`STRUCTURE_ENABLE=false` 只影响**新接入**的切片（不生成新 section_path/clause）；存量 chunk 仍带旧 section_path，若其 `context_version=1` 且前缀开关为 true，前缀仍可能使用旧 section_path。若要求完全回滚，必须重切存量文档；文档与验收记录必须写清“仅新接入生效”。
- **代码回滚**：旧代码读取新 anchor 时忽略新增键，兼容；新代码读取旧 anchor 时自动降级。
- 无需数据库迁移。

## 8. 测试计划（Agent4 交叉测试）

### 8.1 测试分层（P1-8）

| 层 | 运行方式 | 允许真实网络/PDF | 判定 |
|---|---|---|---|
| 默认单元/集成 | `pytest tests` | 禁止真实网络、真实 PDF/DOCX 解析；用假 loader/fixture 文本或已提交的抽取文本 | 必须通过；skip 不计通过 |
| 语料门（opt-in） | `FINRAG_CORPUS_DIR=... pytest tests/test_chunking_corpus.py`，仅 Agent4/Agent5 手动 | 允许读取真实 PDF/DOCX/HTML，禁止联网 | 输出覆盖率与数据来源；skip/缺目录不得记为通过 |
| 性能门（opt-in） | 同语料门或独立 `test_chunk_perf.py` | 允许真实 10.9MB 文本 | 超时即失败；引用本方案实测基准 |

### 8.2 新增测试文件（Agent3 编写）

| 文件 | 覆盖 |
|---|---|
| `tests/test_chunk_tokens.py` | 估算公式、预算、预留、P1-1 边界、性能微基准 |
| `tests/test_chunk_headings.py` | 标题/条款/TOC（制表符）/误报/路径正确性 |
| `tests/test_chunk_windows.py` | 窗口、overlap、数字守卫、硬上限、真实/密集合成性能 |
| `tests/test_chunk_tables.py` | 表头/单位/标题/行组/单行超限/char_exact/数值多重集 |
| `tests/test_chunk_context.py` | 前缀长度/确定性/旧 anchor 降级/运行期关闭/提示词格式 |
| `tests/test_chunk_structure.py` | 结构切分、running 继承、合并、anchor、880 表兼容、文档隔离 |
| `tests/test_chunking_corpus.py` | opt-in 真实语料覆盖率/结构门（缺目录 skip，**skip 不算通过**） |
| `tests/test_ingest_async.py`（追加） | T-INT-06 异步 anchor/独立性 |

### 8.3 用例表（全部落地）

| ID | 类型 | 输入/操作 | 期望 |
|---|---|---|---|
| T-TOK-01 | 单元 | `""`、`"中"*100`、`"a1"*30` | 0、100、20 |
| T-TOK-02 | 单元 | 默认 policy | `effective_chars(1024)=870`；带预留 100 仍 870 |
| T-TOK-03 | 性能（离线） | `"第一句话。"*2_000_000`（无数字，约 10.9MB） | `estimate_tokens` ≤2s；`split_windows` ≤2s（实测 0.44–1.07s） |
| T-TOK-04 | 单元 | `max_tokens=100`、前缀预留、floor | 有预留时 floor=0；返回 ≤0 被 chunker/配置拒绝，**不得**返回 64 突破 100 token |
| T-TOK-05 | 手动（部署） | 最长 20 条 chunk 用实际 tokenizer 抽查 | 不超模型上限；记录模型/版本（P2-1） |
| T-HEAD-01 | 单元 | `第X章/第X节/第X条` | 层级 2/3/clause，路径正确 |
| T-HEAD-02 | 单元 | `一、（一）1.1`、Markdown `##` | 对应层级入栈 |
| T-HEAD-03 | 单元 | `第一章 总则\t6`、`第一章 总则......12`、`目 录` | 均不进标题栈（制表符 TOC 必须覆盖） |
| T-HEAD-04 | 单元 | `科目 | 金额`、`1.5亿元`、长正文行 | 均不识别为标题 |
| T-HEAD-05 | 语料/单元 fixture | 真实法规 DOCX（交易规则 483 段） | 候选 30、TOC 0；路径非空 96.8%、路径正确 96.8%；不得出现 `toc*` 路径 |
| T-HEAD-06 | 单元 fixture | 审核规则 DOCX 58 条（36 条 >60 字） | 条款召回 58/58；`split_sections` 带 clause 的 span 58/67 |
| T-HEAD-07 | 集成文本 | 两页：page1 末“第三章 业务规则”，page2 无标题 | page2 首 chunk `section_path=["第三章 业务规则"]` |
| T-WIN-01 | 单元 | 旧文本 `"第一句话。"*200`, size=200/overlap=40 | 长度 ≤200、seq 连续（复核既有断言） |
| T-WIN-02 | 单元 | `"营业收入12.5亿元，同比增长20%。"` 在切点附近 | `12.5亿元`、`20%` 不被切开 |
| T-WIN-03 | 单元 | `2025年12月31日` 跨窗口边界 | 日期完整 |
| T-WIN-04 | 单元 | 千分位 `1,234,567.89` | 完整 |
| T-WIN-05 | 单元 | size=10，数字 token 长 20 | 硬切 + `protected_token_hard_cut`，不得超 size；warning 进 anchor |
| T-WIN-06 | 单元 | overlap 起点落在数字中间 | 起点移到 token 末尾或取消 overlap |
| T-WIN-07 | 单元 | 无句读连续文本 | 每块 ≤size，末块不丢字 |
| T-WIN-08 | 性能（opt-in） | Apple 10-K 10,902,198 字符（77,716 token） | 全量 ≤2s（实测 0.29–0.55s）；最大块 800；0 个切点在 token 内部 |
| T-WIN-09 | 性能（opt-in） | 数字密集 10.9MB（日期/金额/%） | 全量 ≤2s（实测 0.68–0.78s）；最大块 795 |
| T-WIN-10 | 单元 | `overlap=199, size=200` | chunker 内 clamp 到 100；块前进 >0，无死循环 |
| T-TAB-01 | 单元 | 既有 880 字表格 | 1 块且 text 完全相等 |
| T-TAB-02 | 单元 | 3000 行 × 28 字符（≈82K） | 每块 ≤1275 字符，块首部含表头，行区间连续；`table_max_rows` 仅在切分时生效 |
| T-TAB-03 | 单元 | 带 `单位：人民币元` 行 | 每块重复表头+单位，unit 行不入数据行 |
| T-TAB-04 | 单元 | 表前标题行 `合并资产负债表` | 每块重复标题；chunk 首行是标题、第二行是表头；anchor.table_title 存在 |
| T-TAB-05 | 单元 | 单行 4KB（含大单元格） | 按单元格切，label 重复，`row_start=row_end`、`cell_part` 递增，warning=`cell_split` |
| T-TAB-06 | 单元 | CSV 引号内换行 | `table_text` 归一化为空格，行数不膨胀 |
| T-TAB-07 | 属性 | 随机 50 表（固定种子） | 去 title/header/unit 后按 `(row, cell_part)` 拼接与源数据行一致 |
| T-TAB-08 | 单元 | 无 " \| " 的单列文本 | 走窗口兜底，anchor 无表头字段 |
| T-TAB-09 | 单元 | 82K CSV 行组 | 第 1 组 `char_exact=True`；第 2 组 `False` 且 `chunk.text` 非源连续子串；断言 `data_char_*` 切片从数据行开始 |
| T-TAB-10 | 单元 | 82K CSV 数值归一化 | 源/输出各 9,922 个数字，missing=0；旧口径“仅输出扣表头”会缺 2，测试用新函数 |
| T-TAB-11 | 单元 | 单元格内含 `" | "` | 不因管道符错列；`cell_sep_escaped` warning |
| T-TAB-12 | 单元 | 表头超 60% 预算 | 整表统一截断到 12 字符 + `…`，各块表头一致，warning=`header_truncated` |
| T-TAB-13 | 单元 | 长表头（>40 字符，≤200） | anchor.table_header 保留 ≤200；前缀视图只取前 40 + `…` |
| T-CTX-01 | 单元 | 正文 chunk（title+路径+条款） | 前缀 ≤100，含三段信息 |
| T-CTX-02 | 单元 | 表格 chunk（长表头 86/200 字符 + unit + row） | 前缀含 `header[:40]…`、unit、行区间；长表头精确断言通过 |
| T-CTX-03 | 单元 | 同 chunk 调两次 | 结果完全一致 |
| T-CTX-04 | 单元 | 存盘→`load_chunks`→重建 | 前缀与原前缀一致 |
| T-CTX-05 | 单元 | 旧 anchor（无 context_version） | `index_text==text`，`prompt_suffix==""` |
| T-CTX-06 | 单元 | anchor 有 `context_version=1` + `prefix_enabled=False` | `index_text==chunk.text`、`prompt_suffix==""`、`prefix_for==""` |
| T-CTX-07 | 集成 | `HybridIndex(prefix_enabled=False)` 重载含前缀 chunk | BM25 文本 == chunk.text；`_load()` 后无前缀 |
| T-CTX-08 | 单元 | 前缀含 `[1]` 形态的 title/section | 来源行清洗为 `（1）`，不干扰引用编号 |
| T-CHK-01 | 单元 | 两短句分属不同条款 | 不合并 |
| T-CHK-02 | 单元 | 同条款两短句 | 合并（≤merge_cap） |
| T-CHK-03 | 单元 | 表格相邻正文 | 永不合并 |
| T-CHK-04 | 单元 | 超长条款 | 仅条款内部 overlap，标题处不重叠 |
| T-CHK-05 | 单元 | 新切片（正文/表格/合并） | 正文 anchor 含 strategy_version=2/block_index/char_start/char_end/char_exact=True 且切片可复现；表格含 data/header span 且 `char_exact` 与实际一致；合并 `char_exact=False` + `fragment_spans` |
| T-CHK-06 | 单元 | 合并后 char span | `fragment_spans` 存在、≤8；`source[char_start:char_end] != chunk.text` 不视为错误 |
| T-CHK-07 | 单元/语料 | 全部 chunk anchor 序列化 | p95 ≤900B、单条 ≤2048B；240 条代表性样本实测 p95=742B |
| T-CHK-08 | 集成 | PDF 两页块经 `FixedWindowChunker.chunk` | page2 首 chunk 继承 page1 末路径（T-HEAD-07 的 chunker 级复现） |
| T-CHK-09 | 单元 | 同一 chunker 连续 `chunk(docA)`、`chunk(docB)` | docB 首 chunk 的 running_path 为空，不继承 docA |
| T-CHK-10 | 单元 | `keep_table_whole=False` | 回退窗口 size/overlap == policy.size/overlap；anchor 无 table_header/row_* |
| T-INT-01 | 集成 | 82K CSV 经 `IngestService`（假 embedder） | 全链路 indexed，chunk 数 >1，每块 ≤1275；anchor char span 可定位数据行 |
| T-INT-02 | 语料/集成 | 真实法规 DOCX（交易规则） | section 路径非空 ≥80%、路径正确 ≥80%；TOC 不入栈 |
| T-INT-03 | 语料（opt-in） | 真实年报 PDF（250 页） | carry 覆盖率 ≥60%（实测 99.7%）；逐块对照 47.8% 必须复现；无 fixture 时 skip 不算通过 |
| T-INT-04 | 集成 | prompt 构建 | `[n] 原文` 连续；来源行在定界符内；prefix_enabled=False 无来源行 |
| T-INT-05 | 集成 | 同来源二次接入 | version+1，chunk 集合一致；旧切片先删后 upsert 顺序不变 |
| T-INT-06 | 异步集成 | `/documents/async` → 202 → INDEXED | anchor 含 strategy_version=2；正文 char_exact=True；`warnings` ≤3 |
| PERF-01 | 手动（opt-in） | 10.9MB 真实 Apple 全量 chunk | ≤2s（实测 0.29–0.55s） |
| PERF-02 | 手动（opt-in） | 82K CSV 全量 chunk | ≤0.3s（实测 <0.1s） |

### 8.4 命令

```bash
# 基线收集（当前必须 207；以实际收集数为准）
.venv/Scripts/python.exe -m pytest tests --collect-only -q

# 新增切片套件
.venv/Scripts/python.exe -m pytest tests/test_chunk_tokens.py tests/test_chunk_headings.py \
  tests/test_chunk_windows.py tests/test_chunk_tables.py tests/test_chunk_context.py \
  tests/test_chunk_structure.py -q

# 异步回归
.venv/Scripts/python.exe -m pytest tests/test_ingest_async.py -q

# 全量回归（约 420s）
.venv/Scripts/python.exe -m pytest tests -q

# lint 门（仅 src；tests 有 311 个历史错误，不作为门）
.venv/Scripts/python.exe -m ruff check src

# opt-in 语料门（真实 PDF/DOCX；缺目录 skip，不得记为通过）
FINRAG_CORPUS_DIR="D:/workspace/AI-RAGFinance/docs/测试资料" \
  .venv/Scripts/python.exe -m pytest tests/test_chunking_corpus.py -q
```

## 9. 验收标准（Agent5）

| 门 | 阈值 | 命令/判定 |
|---|---|---|
| 回归门 | **207** + 新增测试全过；`ruff check src` 0 告警 | §8.4；失败即拒收；不要求 tests lint 全绿 |
| 语料门 | mock 接入 smoke 100 份单独报告；真实 82K CSV 每块 ≤1275 字符 + 表头重复 + 数值多重集 missing=0（统一归一化） | `test_chunk_tables` + 语料脚本；任一缺失数字即拒收 |
| 结构门 | DOCX 路径正确 ≥80%；PDF carry ≥60%；HTML ≥80% | 真实 PDF/DOCX/HTML 或离线抽取 fixture；报告“路径非空/路径正确”两列；skip 不算通过 |
| 性能门 | 10.9MB 真实 TXT ≤2s；10.9MB 数字密集 ≤2s；82K CSV ≤0.3s；O(n) 有证明 | T-WIN-08/09、PERF-01/02；实测超时即拒收 |
| 契约门 | 新 chunk 100% `strategy_version=2`；p95 ≤900B、单条 ≤2048B；`PRAGMA table_info(chunks)` 无新增列；`char_exact` 与实际一致 | T-CHK-05/07 + 脚本；表格行组不得声称单 span 可还原 |
| 提示词门 | `[n] 原文` 连续；snippet 不含前缀；旧 chunk 无来源行；`prefix_enabled=False` 时 anchor=1 也无来源行 | `test_generation`/`test_pipeline`/T-CTX-06 |
| 回滚门 | 关闭前缀后新查询/新接入退回原文；文档写明旧向量需重建；关闭结构只影响新接入 | T-CTX-06/07 + §7.4 |
| 异步门 | 202→INDEXED；file_id 流程；失败保留旧版本；recover；多文档无状态泄漏 | `test_ingest_async.py` + T-INT-06/T-CHK-09 |

判定规则：任一硬门失败即拒收；阈值例外必须附实测数据与回滚方案；不得通过修改测试绕过；不得把 skip 记为通过。

## 10. Agent3 实施任务清单（零上下文可执行）

> 每个 Step 先写失败测试，再实现；每步结束执行自检并提交（提交由 Agent3 负责，非本方案强制）。

### Step 0 基线与准备
- 运行 `pytest tests --collect-only -q`，确认 **207**（Agent1 时为 202；以实际输出为准）；`ruff check src` 确认 0。
- 只读确认 `tests/test_ingest_async.py` 存在（673 行、14 测试）与 `ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)` 两处使用。

### Step 1 策略与配置
- 文件：`src/finrag_saturn/types.py`、`src/finrag_saturn/config.py`、`.env.example`、`tests/test_config.py`（追加）。
- 内容：ChunkPolicy 7 字段；Settings 7 字段 + P1-1 校验 + `overlap <= size//2` + env 字段集；`.env.example` 追加（§4.2）。
- 自检：`pytest tests/test_config.py -q`、`ruff check src`。
- 完成标志：默认 `ChunkPolicy().max_tokens == 1024`；`chunk_max_tokens=100` + 前缀开启抛 `ValueError`；默认配置可构造。

### Step 2 token 估算
- 文件：`src/finrag_saturn/core/ingest/tokens.py`、`tests/test_chunk_tokens.py`。
- 自检：T-TOK-01/02/03/04；10.9MB 计时。
- 完成标志：估算函数 O(n)，无正则全量遍历；`effective_chars` 有前缀预留时 floor=0。

### Step 3 窗口与数字守卫
- 文件：`src/finrag_saturn/core/ingest/windows.py`、`tests/test_chunk_windows.py`。
- 自检：T-WIN-01..10；`pytest tests/test_protocols.py -q`。
- 完成标志：无全量 `protected_spans`；Apple 10.9MB ≤2s 且 0 token 被切；硬切 warning 可无丢失地传到 chunker；既有窗口断言通过。

### Step 4 结构识别
- 文件：`src/finrag_saturn/core/ingest/headings.py`、`tests/test_chunk_headings.py`。
- 自检：T-HEAD-01..07；真实 DOCX fixture（或离线抽取文本）统计候选/TOC/路径正确性。
- 完成标志：制表符 TOC 排除；长条款召回 58/58；`seed_path/seed_clause` 生效。

### Step 5 表格行组与 anchor
- 文件：`src/finrag_saturn/core/ingest/tables.py`、`src/finrag_saturn/adapters/parsers/common.py`、`tests/test_chunk_tables.py`。
- 自检：T-TAB-01..13；`pytest tests/test_ingest.py::test_csv_loader_as_single_table_block -q`。
- 完成标志：82K fixture 每块 ≤1275、最大 1,274；data/header/title span 与 `char_exact` 断言通过；数值归一化 missing=0。

### Step 6 前缀与运行期开关
- 文件：`src/finrag_saturn/core/ingest/context.py`、`tests/test_chunk_context.py`。
- 自检：T-CTX-01..08。
- 完成标志：前缀 ≤100；长表头前缀 `header[:40]…`；`prefix_enabled=False` 时 anchor=1 仍退回原文；来源行 `[n]` 清洗。

### Step 7 Chunker 编排与异步独立性
- 文件：`src/finrag_saturn/core/ingest/chunkers.py`、`tests/test_chunk_structure.py`、`tests/test_ingest_async.py`（仅追加）。
- 自检：T-CHK-01..10、T-INT-06、T-WIN-01、T-TAB-01；`pytest tests/test_protocols.py tests/test_ingest.py tests/test_ingest_async.py -q`。
- 完成标志：running_path/clause 文档级继承、换文档重置；`d.section` 规则；三类分支合流；seq 连续；anchor 齐全；880 表兼容；keep_table_whole=False 回退旧窗口。

### Step 8 索引与提示词接入
- 文件：`src/finrag_saturn/adapters/stores/hybrid_index.py`、`src/finrag_saturn/core/generation/prompts.py`、`src/finrag_saturn/core/generation/answer.py`、`src/finrag_saturn/bootstrap.py`、相关测试追加。
- 自检：T-CTX-06/07、T-INT-04；`pytest tests/test_retrieval.py tests/test_generation.py tests/test_pipeline.py -q`。
- 完成标志：embedding/BM25/prompt 全部使用运行期 `prefix_enabled`；`[n] 原文` 断言通过；snippet 不变。

### Step 9 解析器结构字段
- 文件：`src/finrag_saturn/adapters/parsers/docx.py`、`html.py`、`excel.py`；追加解析器测试。
- 自检：`pytest tests/test_ingest.py -q`；真实 DOCX 结构统计。
- 完成标志：DOCX 跳过 `toc*`/目录区域；表格按文档顺序输出并继承 section；HTML h1-h6 有测试；既有断言不变。

### Step 10 bootstrap 与全量回归
- 文件：`src/finrag_saturn/bootstrap.py`（如上）。
- 自检：

```bash
.venv/Scripts/python.exe -m pytest tests --collect-only -q   # 207 + 新增
.venv/Scripts/python.exe -m pytest tests -q                  # 全量
.venv/Scripts/python.exe -m ruff check src
```

- 完成标志：207+ 全过、`ruff check src` 0；PERF-01/02 达标；异步测试全过；`git diff --stat` 仅预期文件（Agent3 自查，不含本方案禁止的 git 写操作）。

### Step 11（阶段 2）P0-6 校验
- 文件：`src/finrag_saturn/core/ingest/quality.py`、`src/finrag_saturn/services/ingest_service.py`、`tests/test_chunk_quality.py`。
- 自检：数值缺失场景失败且旧切片保留；审计 detail 含 chunk_audit；同一归一化函数处理源/输出。
- 完成标志：82K CSV missing=0；`repeated_labels` 单列。

### Step 12（阶段 2）P0-5 预算
- 文件：`src/finrag_saturn/core/generation/budget.py`、`core/pipeline.py`、
  `core/generation/answer.py`、`core/generation/prompts.py`、`tests/test_generation_budget.py`。
- 自检：`max_context_chars` 生效；引用编号与 hits 对齐；至少保留 1 条；窗口重叠
  只裁剪渲染文本，引用 snippet 仍取原 chunk。

## 11. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| token 估算低估 | embedding 超限 | 0.85 安全系数 + 前缀预留 + 模型画像；T-TOK-05 用真实 tokenizer 抽查 20 条最长 chunk |
| 标题误报 | 错误的 section 边界 | 行长/标点/TOC（含制表符）/表格行多重防护；T-HEAD-03/05；可关闭 structure_enable（仅新接入） |
| PDF 跨页丢失 | 页首无 section | running_path 文档级继承（实测 99.7%）；T-CHK-08/T-INT-03 真实 PDF |
| 表格 char span 误用 | 高亮/定位错位 | data/header/title span 分离 + `char_exact`；T-CHK-05/T-TAB-09 断言可复现性 |
| 前缀回滚失效 | 关闭配置仍带前缀 | 运行期 `prefix_enabled` 贯穿 BM25/prompt；T-CTX-06/07；文档写明向量需重建 |
| 表格边界（合并单元格、引号换行） | 行错位/数字丢失 | `table_text` 归一化 + `|`→`｜`；按行/单元格属性测试；P0-6 统一数值多重集 |
| 单行/单单元格超长 | 超硬上限 | 单元格切分 + `cell_part` + 数字守卫 + warning；验收扫描最长 chunk |
| BM25 IDF 漂移 | 召回轻微变化 | 前缀 ≤100；同 index_text；运行期可关；既有检索测试守护 |
| 提示词断言破坏 | 回归门失败 | 原文紧贴 `[n] `，来源行后置；`test_generation` 守护 |
| 性能退化 | 10.9MB 超 2s | 有界邻域 + 窗口 finditer；禁止全量 spans；T-WIN-08/09 实测门 |
| 非原子重索引 | 中途失败丢旧切片 | P0-6 在删除前校验；P1 事务化；本期文档标注 |
| anchor 膨胀 | SQLite 体积 | cap + `_finalize_anchor` 2048B；p95 742B；不写 rows |
| 解析器改动回归 | CSV/HTML 断言失败 | 最小字段修改；解析器专项测试；DOCX 表格顺序单独测试 |

## 12. 开放问题（3 个，附推荐答案）

1. **生产 embedding 模型是否确定为 bge-large-zh-v1.5（512 token）？**
   推荐：若确定，部署时设置 `CHUNK_MAX_TOKENS=512`、`CHUNK_TABLE_MAX_TOKENS=512`、`CHUNK_TOKEN_SAFETY=0.8`（需满足 ≥164 校验），接受大表更碎；若可升级，推荐 bge-m3（8K）并保持默认预算。

2. **P0-6 数值多重集不一致时失败还是告警？**
   推荐：统一归一化（源/输出都剔除 title/header/unit、排除首列标签）后，源数字缺失即失败并保留旧切片；仅重复表头/重复 label 记 warning。数字完整性优先于接入成功率。

3. **上下文前缀是否同时用于 BM25，还是仅 embedding？**
   推荐：二者共用 `index_text`（实现简单、语义一致）；若上线后标题词导致召回噪声，再新增 `FINRAG_CHUNK_PREFIX_BM25_ENABLE`（P1）单独关闭 BM25 前缀，不改存储。

## 13. P2 处理清单

1. `estimate_tokens` 的保守上界需按部署模型抽查：T-TOK-05 用手动脚本对最长 20 条 chunk 用真实 tokenizer 校验，记录模型/版本。
2. `_merge_fragments` 插入 `"\n"` 后 `char_end` 沿用末片段、文本与跨度不一致：已用 `char_exact=False` + `fragment_spans`（≤8）解决。
3. 表格快速路径忽略 `table_max_rows`：§4.6 规则 5 与 §5.2 明确“仅在必须切分时生效”，不是硬上限。
4. 表头/单位/标题启发式脆弱：`table_plan_uncertain` warning + 窗口回退（§4.6 规则 12）。
5. 单元格内含 `" | "`：`table_text` 把单元格内 `|` 转 `｜`，tables 按 `" | "` 切分；`cell_sep_escaped` warning（§4.6 规则 11）。
6. 表头超 60% 预算时逐块截断不一致：整表统一截断一次（§4.6 规则 8）。
7. DOCX 表格统一追加末尾：改为按文档顺序输出，继承当前 section（§4.9）。
8. drawio：补 anchor 字段、回滚开关、异步链路、措辞与阶段 2 连线（附录 A）；已于 2026-11-17 更新为 P0-1..P0-6，阶段 2 标注“已实施”。
9. lint 范围：`ruff check src` 为门；tests 有 311 个历史错误，不承诺 `ruff check src tests` 全绿（§8.4/§9）。
10. 语料门拆分：mock 接入 smoke 与真实结构门分开报告；mock 不能替代结构覆盖验收（§8.1/§9）。
11. `prompt_suffix` 来源行 `[n]` 清洗为 `（n）`，避免干扰引用解析（§4.7）。
12. `structure_enable=False` 只影响新接入；存量 chunk 的 section_path 仍存在，若前缀开关打开仍可能使用；完全回滚需重切（§7.4）。

---

## 附录 A 架构图内容对照

`docs/架构图-切片改造方案.drawio` 单页必须覆盖：

- 同步链路：上传/本地路径 → Parser → blocks → headings → 表格/结构/窗口三分支 → anchor → context.py 前缀 → Embedding/BM25/Prompt。
- 异步链路：`/api/v1/documents/async` → `prepare`（PENDING）→ `IngestRunner` 单 worker → `process`（materialize/解析/`chunk`/删旧/upsert）→ INDEXED；图中与同步链路共用 chunker。
- anchor 框补齐：`strategy_version/context_version/block_index/block_kind/section_path/clause/page_start/char_start/char_end/char_exact/data_char_*/header_char_*/title_char_*/warnings`。
- 回滚开关：`STRUCTURE_ENABLE`、`CONTEXT_PREFIX_ENABLE`、`KEEP_TABLE_WHOLE` 以虚线开关框出现；图例不得只写“阶段 2”。
- 表格措辞：统一为“首部含表头（标题行可选前置）”，不得写“首行表头”。
- 阶段 2 虚线必须锚到具体模块：P0-5→`core/generation/budget.py`、P0-6→`quality.py`/`ingest_service.py`（删除前）。
- 验收门：回归、语料、结构、性能、契约、提示词、回滚、异步、生成预算、接入审计。

## 附录 B 关键文件索引

- `src/finrag_saturn/core/ingest/chunkers.py`
- `src/finrag_saturn/core/ingest/{tokens,headings,windows,tables,context,quality}.py`（新增）
- `src/finrag_saturn/types.py`
- `src/finrag_saturn/config.py`
- `src/finrag_saturn/bootstrap.py`
- `src/finrag_saturn/adapters/parsers/{common,csv,docx,excel,html,pdf,text}.py`
- `src/finrag_saturn/adapters/stores/hybrid_index.py`
- `src/finrag_saturn/core/generation/{prompts,answer,budget}.py`
- `src/finrag_saturn/services/{ingest_service,ingest_runner}.py`
- `src/finrag_saturn/api/routers/documents.py`
- `tests/test_ingest_async.py`（673 行、14 测试，既有异步回归）
- `reports/chunking-agent1-review.md`（评审依据）
- `docs/架构图-切片改造方案.drawio` / `.png`
- `C:\Users\Bobby\AppData\Local\Temp\agent2_revision_sim.py`（实测脚本，仓库外）

## 附录 C Agent1 复审结论与实施前补丁（N1-N5）

Agent1 于 2026-11-16 完成 v2 复审：**APPROVED**，5 个 P0 与 11 个 P1 全部通过，无新增阻塞项。完整核验见 `reports/chunking-agent1-rereview.md`。以下 5 条为编码前必须落实的补丁（Agent3 在 Step 1-4 内处理，不改变总体架构）：

1. **N1 伪代码补全**：`_Draft` 必须承载 `data_char_*`/`header_char_*`/`title_char_*`/`unit_char_*`（或 `table_spans` 字典），供 `_to_chunk` 透传；定义 `merge_cap = min(p.size * 2, effective_chars(...))` 与 `narrative_budget`；`_table_drafts` 回退分支先初始化 `warnings` 再累加，避免丢失 `TablePiece.warnings`。
2. **N2 长 token 扩张耗尽告警**：`_token_span_containing` 扩张 10 次仍失败时返回“无法定位”，`split_windows` 硬切并追加 `protected_token_hard_cut` warning（§4.5/§4.8 承诺必须兑现）。T-WIN-05 夹具改用受保护形式（日期/金额/千分位），不得用裸 20 位整数。
3. **N3 异步失败语义分阶段**：解析阶段失败恢复 `base_status`（旧版本可用）；提交阶段（已 `delete_document`）失败置 `FAILED`，旧切片可能已丢失。§9 异步门按阶段分别措辞，并保留该非原子风险说明。
4. **N4 prefix 关闭时的 floor 预算**：`prefix_enabled=False` 时同样校验 `max_tokens * chars_per_token >= floor`（或按 token 预算约束 floor），避免 `chars_per_token=0.5` + `max_tokens=64` 时 floor=64 字≈128 token 超硬预算。
5. **N5 TOC 区域退出条件**：DOCX 跳过目录区域后，首个正文标题的判定同时接受文本标题与样式标题（`Heading 1..9`/`标题 1..9`），避免样式标题不被 `detect_heading` 识别时继续跳过正文。

复核口径补充：`char_exact` 一律断言 `block_text[start:end].strip() == chunk.text`；既有 207 项测试必须全绿；性能门以同机复测为准（Agent1 独立实现 0.60–0.92s，仍低于 2s）。
