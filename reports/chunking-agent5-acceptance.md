# 切片改造 v2 验收报告（Agent5）

- 日期：2026-11-17
- 范围：`chunking-agent2-plan.md` 阶段 1（P0-1..P0-4 + N1-N5）与阶段 2（P0-5 生成端预算、P0-6 接入前审计）
- 结论：**修复后复验通过 + 阶段 2 实施通过**（开放 BLOCKER/MAJOR 均为 0；残余风险见 §4）。10 个验收门均有本机实测数据；交叉测试（Agent3/4）发现的 BLOCKER/MAJOR 已修复；两独立复核发现的 5 核心 + 2 集成 MAJOR（跨块合并重叠）已全部修复并复验，详见 `reports/chunking-fix-verification.md`；阶段 2 实现与证据详见 `reports/chunking-phase2-verification.md`
- 修订说明：原 §2 的 81,018 字符 CSV 为合成 fixture，HTML 仅统计 `.html`；下表已替换为真实语料与 21 个 HTML 系文件口径。2026-11-17 补充阶段 2 的生成预算门、接入审计门与最新回归数据（396 passed）
- 未提交代码（按约定）；`reports/` 与新增切片模块仍为未跟踪文件

## 1. 交叉测试发现与修复

### 核心侧（Agent A）

| 编号 | 问题 | 修复 | 回归测试 |
|---|---|---|---|
| M1 | `table_plan_uncertain` 未按 §4.6-12 回退，表头前说明行在行组切分中丢失 | `chunkers._table_drafts` 对不确定计划回退窗口并保留 warning | `test_uncertain_plan_falls_back_to_window` |
| M2 | 首列 label 不计入预算，长 label 产出 262 > 200 字符切片 | `tables._split_row_cells` label 逼近预算时整行窗口切分 | `test_long_label_row_stays_within_budget` |
| M3 | seed 层级用 `enumerate(start=1)` 伪造，同层“第三章”变成“第二章”子节 | `headings.split_sections` 用 `detect_heading` 推导 seed 层级，未识别时父级 +1 | `test_seed_sibling_heading_replaces_instead_of_nesting` |
| M4 | `warnings[:3]` 可能挤掉 N2 `protected_token_hard_cut` | 新增 `tables.cap_warnings`：硬切警告优先，贯穿 `_make_piece`/`_merge_fragments`/`_to_chunk`/`_finalize_anchor` | `test_hard_cut_warning_survives_cap` |
| M5 | `format` 未截断，构造 5000 字符 format 时 anchor 5197B | anchor 中 format cap 40，并纳入 `_finalize_anchor` 截断/删除序列 | `test_long_format_capped_in_anchor` |
| M6 | 表格 desc 最终 `desc[:60]` 可能切断数字串 | `context._table_desc` 表头/单位/最终截断统一走 `_safe_cut` | `test_table_desc_truncation_keeps_row_number_intact` |
| M7 | 无数据行表格（表头 + 单位）包络 `char_end` 不含单位行 | `tables._make_piece`/`split_table` 快路径包络纳入 title/unit end | `test_header_unit_only_table_envelope_includes_unit` |
| M8 | `section_path[:4]` 丢弃最深章节 | `chunkers._to_chunk` 改为 `section_path[-4:]` | `test_table_anchor_keeps_deepest_section_path` |

### 集成侧（Agent B，已在前一轮修复）

DOCX TOC 退出/短正文、路径尾重复、HTML layout 表格标题与元数据标题、Excel sheet 路径、上下文单位重复、配置提示语均已修复；本轮结构门复测未回退。

## 2. 验收门（10 门）

| 门 | 阈值 | 复验实测 | 判定 |
|---|---|---|---|
| 回归门 | 全量通过；`ruff check src` 0 | `pytest tests -q`：**396 passed, 5 skipped**（601.51s）；skip 为 opt-in 语料/性能门，已单独执行通过；`ruff check src` **All checks passed**（全量 `tests` 的既有 `client_e2e` lint 不在本轮范围） | 通过 |
| 语料门 | 真实 82K CSV 每块 ≤1275、表头重复、数值 missing=0 | 真实 `中金所日行情20261110_1_utf8.csv`（SHA-256 见复验报告）：82,542 字符 → **73 chunks**，max **1,274**，表头 **73/73**；11,470 个数值 token，**missing=0 / extra=0**。8 个数据 CSV + `清单.csv` 全部 max≤1,274、表头逐块重复、missing/extra=0；39 个非 PDF 文件接入审计数值缺失 **0** | 通过（原合成 fixture 已替换） |
| 结构门 | DOCX 路径正确 ≥80%；PDF carry ≥60%；HTML ≥80% | DOCX **145/170 = 85.3%**，条款种子误标 **0**；PDF（三一重工 250 页）650 chunks，page≥2 carry **648/649 = 99.85%**，页级 **248/249**，TOC 泄漏 0；HTML+HTM **21 文件 6494/6588 = 98.57%**，路径正确率 **100%**（`.htm` 99.7%，`.html` 75.7%；8 个短公告单文件 <80%，逐文件明细见复验报告） | 通过（21 文件合并口径；单文件明细已披露） |
| 性能门 | 10.9MB 文本 ≤2s；数字密集 ≤2s；82K CSV ≤0.3s；O(n) | opt-in 性能门 **21 passed**（6.67s）；标题密集 16,000 标题由 3.14s 降至 **0.79s**（O(n)）；10MB/数字密集用例仍通过；82K CSV 快速路径保持 | 通过 |
| 契约门 | strategy_version=2 100%；p95 ≤900B、单条 ≤2048B；表结构不变；char_exact 一致 | 39 个非 PDF 真实文件 **24,293 chunks**：v2 **100%**；anchor **p95=505B、max=929B**；>2048B **0**；warnings>3 **0**；非法 fragment span/包络 **0**；表结构未新增列 | 通过 |
| 提示词门 | `[n] 原文` 连续；来源行在定界内；旧 chunk 无来源行；关闭前缀无来源行 | full suite 中 `test_generation`/`test_pipeline` 全过；material 已中和原文伪造的 `[n]`、定界符与 `【来源…】`，并剥离常见零宽字符，正常 prompt_suffix 来源行不受影响 | 通过 |
| 回滚门 | 关闭前缀退回原文；文档写明旧向量需重建；关闭结构仅影响新接入 | 现有 runtime switch/rollback 用例通过；`FINRAG_CHUNK_KEEP_TABLE_WHOLE` 已接入 Settings→ChunkPolicy；README 与 `.env.example` 保留旧向量需重建/重切语义；前缀预算下限已同步为 167 | 通过 |
| 异步门 | 202→INDEXED、file_id、失败保留旧版本、recover、无状态泄漏 | `tests/test_ingest_async.py` **30 passed**；新增提交失败快照恢复、恢复失败显式 FAILED、TOC 计数清理用例；T-CHK-09 跨文档隔离通过 | 通过 |
| 生成预算门（阶段 2） | 预算内 hits；至少 1 条；引用编号对齐；引用不受渲染截断影响 | `tests/test_generation_budget.py` **6 passed**：预算/至少一条、相邻同窗去重、去重后计费、首条超限仅截断渲染文本、citation snippet 去表格脚手架、pipeline 在 generator 前裁剪；`max_context_chars` 默认 8000 且 `<1` 校验失败 | 通过 |
| 接入审计门（阶段 2） | 数值多重集缺失阻断；表头/覆盖告警不阻断；失败保留旧切片 | `tests/test_chunk_quality.py` **7 passed**；真实语料 39 文件 24,293 chunks：`numeric_failed_documents=0`、`numeric_missing_total=0`、`tables_without_header=0`；篡改数值重提抛 `ChunkAuditError`、版本与旧切片不动；`/documents/quality` 新增 `chunk_quality` 聚合 | 通过 |

## 3. 复现命令

```bash
.venv/Scripts/python.exe -m pytest tests -q
.venv/Scripts/python.exe -m ruff check src
.venv/Scripts/python.exe -m pytest tests/test_ingest_async.py -q
.venv/Scripts/python.exe -m pytest \
  tests/test_generation_budget.py tests/test_chunk_quality.py -q   # 13 passed
FINRAG_CORPUS_DIR="D:/workspace/AI-RAGFinance/docs/测试资料" \
  .venv/Scripts/python.exe -m pytest tests/test_chunking_corpus.py -q   # 3 passed / 190.6s
FINRAG_PERF_TESTS=1 .venv/Scripts/python.exe -m pytest \
  tests/test_chunk_tokens.py tests/test_chunk_headings.py -q  # 21 passed / 6.7s
.venv/Scripts/python.exe scripts/chunking_acceptance_probe.py --pdf
```

契约 p95 / 82K 数值多重集 / 结构门 / 接入审计统计为本报告附带的
`scripts/chunking_acceptance_probe.py` 与真实语料实测（数据源：`docs/测试资料`
62 PDF、6 DOCX、13 HTML、8 HTM、8 CSV + `清单.csv`、2 XLSX、1 TXT；PDF 抽样
250 页年报）。A5 原报告中的 81,018 字符 CSV 是合成 fixture，已由真实 82,542
字符文件替换。阶段 2 的实现与逐项证据见 `reports/chunking-phase2-verification.md`。

## 4. 残余风险与说明

- `table_plan_uncertain` 回退窗口后不写表头/行区间字段（plan §4.6-12 设计），表格定位能力下降但数据不丢；PDF 整册 chunk 数由 711 变为 650 属于该回退的预期结果，carry 门仍满足。
- 长 label 行退化为整行窗口切分时不重复首列 label，以 `single_cell_split` + `cell_split` warning 标记（预算优先于 label 重复）。
- 13 个 `.html` 合并非空率 75.7%，7 个短公告单文件 <80%（导航/日期/页脚块不伪造路径）；21 个 HTML 系合并门 98.6% 通过。HTML 标题启发式对复杂版式仍可能漏判，路径正确率为结构性校验。
- 提交阶段现采用快照/补偿：upsert 失败会恢复旧版本；大库重提需全量快照，内存/耗时增加；进程在提交中途崩溃仍走 interrupted→FAILED 清理，不恢复旧版本。
- 多行表头启发式对“全文本前导行后接数值行”可能误报并回退窗口（文本不丢、行定位下降）；日期型列名或列数不一致的多行表头可能漏检。
- 阶段 2 限制：数值审计只覆盖 `is_table` 块，归一化依赖 `" | "` 与首列标签约定；预算按字符估算（前缀按 103 字符上界预留），不保证模型实际 token 上限；相邻窗口去重仅对同块 `char_exact` 候选生效。
- 章节覆盖告警对无标题纯文本与短公告噪声较大（39 个非 PDF 文件中 20 个触发，主要来自 10.9MB Apple 10-K 纯文本与短公告），按设计只告警不阻断；零宽剥离覆盖常见码位但不处理同形字。
