# 切片 v2 复核问题修复与复验报告

- 日期：2026-11-17
- 范围：`reports/chunking-review-core.md` 与 `reports/chunking-review-integration.md` 的 MAJOR/MINOR；阶段 2（P0-5/P0-6）后续已实施，补充证据见 §2.1 与 `reports/chunking-phase2-verification.md`
- 结论：**两组独立复核的 MAJOR 已全部修复并复验**；开放 BLOCKER 0、开放 MAJOR 0；主要 MINOR 已修；阶段 2 已把 n-3/n-4 与零宽/配置遗留项落地；残余风险见 §4
- 工作区：修复未提交 git；`reports/` 与切片模块仍为未跟踪文件

## 1. 修复对照

| 复核项 | 状态 | 修复与证据 |
|---|---|---|
| 核心 M-01 anchor 追加 `anchor_truncated` 后超 2048B | 已修复 | `_finalize_anchor` 先把最终 warnings 写回并参与同一预算循环；极端构造实测 1501B（原 2079B），`tests/test_chunk_structure.py` 覆盖 2047/2048/2055B 边界 |
| 核心 M-02 / 集成 M-1 跨块合并破坏 anchor | 已修复 | `_merge_fragments` 增加 `block_index` 相等约束，禁止跨块合并；真实 39 个非 PDF 文件 24,293 chunks 的非法 fragment span/包络均为 0 |
| 核心 M-03 全角日期/金额被静默切断 | 已修复 | `_TOKEN_CHARS`/`_BROAD_RE`/`_PROTECTED_RE` 纳入全角数字与分隔符；全角日期、全角金额边界违规 0 |
| 核心 M-04 多行表头未触发 `table_plan_uncertain` | 已修复 | `tables._looks_like_multi_row_header` 与表内单位行检测；双行/三行表头用例触发不确定并回退窗口；普通文本+数值行不误报 |
| 核心 M-05 `split_sections` 隐藏 O(H·n) | 已修复 | 用增量 `seen_non_ws` 替代每个标题的前缀切片；16,000 标题由 3.14s 降至约 0.79s，性能门通过 |
| 集成 M-2 HTML 结构门范围/覆盖率 | 已修复 | HTML 识别扩展到 `role=heading`、`aria-level`、常见 class/id 与保守样式启发式；`.htm` 纳入门禁；21 个 HTML 系文件 6494/6588=98.6%，路径正确率 100%，JPM 10-Q 1.5%→99.9% |
| 集成 m-1 DOCX 条款种子误标 | 已修复 | 条款段落前先 flush；DOCX 170 chunks、路径正确 145/170 不变；原误标块降为 0 |
| 集成 m-2 提交阶段非原子 | 已修复 | 重提删除前快照旧 chunks；提交失败清半写入新片并重建旧版本，恢复成功回 indexed+基准版本并记录 error，恢复失败显式 FAILED+`restore_error`；异步 30 passed |
| 集成 m-3 HTML 元数据标题/嵌套表格 | 已修复 | `_is_meta_heading` 改白名单；嵌套表格使用状态栈，外层行保留；新增 HTML 单测 |
| 核心 m-01 TOC 条款行被识别为 clause | 已修复 | TOC/页码判断前移；空格/制表符/点线三变体不再产生 clause 边界 |
| 核心 m-02 无数据行表格 `row_start=0` | 已修复 | 无数据行时不写 row/data char 字段；前缀不再展示“行 0-0”；包络仍覆盖单位行 |
| 核心 m-03 良性数字串伪告警 | 已修复 | 扩张耗尽先验证真实受保护 token；`"12345 "×3000` 伪硬切 0 |
| 核心 m-04 长小数在 "." 处切断 | 已修复 | 句读回退跳过数值 token 内的 "."；702 字符 token 跨界违规 0 |
| 核心 m-05 前缀预留少算 3 字符 | 已修复 | `PREFIX_RESERVE_CHARS=103`，前缀开启最小预算 167；`config.py` 直接引用 tokens 常量，`.env.example` 同步 |
| 核心 m-06 空前缀仍写 `context_version=1` | 已修复 | 仅在 `prefix_for` 实际非空时保留该字段 |
| 核心 m-07 `keep_table_whole=False` 回退超预算 | 已修复 | 回退窗口改为 `min(正文窗口, table_budget)`；低 token 预算测试通过 |
| 核心 m-08 新配置校验无回归 | 已修复 | `tests/test_config.py` 增加非法/合法边界参数化用例 |
| 集成 m-4 A5 82K CSV 数字不可复现 | 已修正 | 改用真实 `中金所日行情20261110_1_utf8.csv`：82,542 字符→73 chunks、max 1,274、表头 73/73、数值 token 11,470、missing/extra 0；SHA-256 见 §2 |
| 集成 n-2 原文 `[n]`/来源行伪造 | 已修复 | material 中 `[n]`→全角括号、定界符→全角、`【来源…】`→全角；问题/历史/prompt_suffix 不受影响 |
| 集成 n-5 `skipped_toc_lines` 陈旧 | 已修复 | 加入 `_PARSE_ARTIFACT_KEYS` 清理 |
| 集成 n-3 citation snippet 噪声 | 已修复 | `CitationBuilder._snippet` 去掉与 `table_title/table_header/table_unit` 完全相等的行、折叠空白、剥离零宽字符，回退原文；`test_citation_snippet_skips_table_scaffolding` |
| 集成 n-4 chunk 级质量报告 | 已实现 | 阶段 2 P0-6：`core/ingest/quality.py` 审计 + `CorpusService.quality_report` 的 `chunk_quality` + `DOC_UPLOAD` detail；真实语料 39 文件数值缺失 0 |
| 核心 N-01/N-02/N-03/N-04 | 记录 | 行序、`cell_sep_escaped`、plan `char_end` 表述、表格回退丢失行定位；不影响数据完整性 |
| 核心 N-05 验收脚本未入库 | 已修复 | 新增 `scripts/chunking_acceptance_probe.py`，可复算本报告核心/契约/CSV/HTML/PDF 指标 |

## 2. 复验数据

| 项目 | 结果 |
|---|---|
| 全量回归 | `pytest tests -q`：**396 passed, 5 skipped**（601.51s；skip 为 opt-in 语料/性能门） |
| Ruff | `ruff check src`：**All checks passed**；改动过的测试文件亦通过 |
| 语料门 | `FINRAG_CORPUS_DIR=... pytest tests/test_chunking_corpus.py -q`：**3 passed**（190.64s） |
| 性能门 | `FINRAG_PERF_TESTS=1 pytest tests/test_chunk_tokens.py tests/test_chunk_headings.py -q`：**21 passed**（6.67s）；16k 标题约 0.79s |
| 契约探针（39 个非 PDF 文件） | 24,293 chunks；anchor p95 **505B**、max **929B**；>2048B **0**；warnings>3 **0**；`strategy_version≠2` **0**；非法 fragment span **0**；非法包络 **0** |
| HTML/HTM 结构门 | 21 文件：**6494/6588 = 98.6%** 路径非空，正确率 **100%**；`.htm` 99.7%，`.html` 75.7%（7 个短公告单文件 <80%，已逐文件输出） |
| CSV 语料 | 8 个数据 CSV + `清单.csv`：299 chunks，全部表头逐块重复，max **1,274**，数值 missing/extra **0** |
| 82K 实测文件 | `05_财务数据/中金所日行情20261110_1_utf8.csv`；SHA-256 `8ca0b31a4b62562c528860e3c783162c4841bbb7d27cd76bc850f8430ca7c6f9`；82,542 字符、73 chunks、max 1,274、表头 73/73、11,470 个数值 token、missing/extra 0 |
| DOCX | 170 chunks；路径正确 145/170 = 85.3%；条款种子误标 **0** |
| PDF | 三一重工 250 页：650 chunks；page≥2 carry **648/649 = 99.8%**；页级 248/249；max anchor 508B；TOC 泄漏 0 |
| 核心边界探针 | 全角日期/金额违规 0；长小数违规 0；良性长数字串伪硬切 0；多行表头触发 uncertain；跨块合并不发生；极值 anchor 1501B |

### 2.1 阶段 2 补充复验（2026-11-17）

| 项目 | 结果 |
|---|---|
| 生成预算门 | `tests/test_generation_budget.py` **6 passed**：预算裁剪、至少 1 条、相邻同窗去重、去重后计费、首条超限仅截断渲染、引用不受截断影响、pipeline 先裁剪 |
| 接入审计门 | `tests/test_chunk_quality.py` **7 passed**；真实语料 39 个非 PDF 文件、24,293 chunks：`numeric_failed_documents=0`、`numeric_missing_total=0`、`tables_without_header=0` |
| 回退窗口假缺失 | JPM 10-K 行中间起始窗口曾误排首列真实值 `191`；`exclude_label=bool(table_header)` 修复后全语料缺失 0 |
| 阶段 2 门合计 | 新增 13 个测试；全量回归由 381 增至 **396 passed**；探针新增 `contract.chunk_audit` 聚合 |
| 实现说明 | 详见 `reports/chunking-phase2-verification.md` |

## 3. 复算命令

```bash
.venv/Scripts/python.exe -m pytest tests -q
.venv/Scripts/python.exe -m ruff check src
.venv/Scripts/python.exe -m pytest \
  tests/test_generation_budget.py tests/test_chunk_quality.py -q
FINRAG_CORPUS_DIR="D:/workspace/AI-RAGFinance/docs/测试资料" \
  .venv/Scripts/python.exe -m pytest tests/test_chunking_corpus.py -q
FINRAG_PERF_TESTS=1 .venv/Scripts/python.exe -m pytest \
  tests/test_chunk_tokens.py tests/test_chunk_headings.py -q
.venv/Scripts/python.exe scripts/chunking_acceptance_probe.py --pdf
```

说明：全量 `ruff check src tests` 仍会报告 `tests/client_e2e/cases.py` 的既有 E501/F401/UP035（非本轮改动）；本轮的 `src` 与改动测试文件均通过。

## 4. 残余风险

1. 13 个 `.html` 的合并非空率为 75.7%，8 个短公告单文件低于 80%；这些块多为导航/日期/页脚，未伪造路径。21 个 HTML 系合并门（98.6%）通过，但若产品要求单文件 80%，仍需继续扩展短公告的标题来源。
2. HTML 标题启发式仅覆盖 role/aria、常见 class/id、粗体/下划线/字号；复杂版式可能漏判；“正确率”是结构性校验，不是人工语义核对。
3. 提交阶段恢复需全量 `load_chunks()` 快照并在失败时重新 embedding；大库重提有内存/耗时开销。进程在提交中途崩溃仍走 interrupted→FAILED 清理，不恢复旧版本。
4. 多行表头启发式对“全文本前导行后接数值行”可能误报，回退窗口会失去行级定位（文本不丢）；日期型列名或列数不一致的多行表头可能漏检。
5. 零宽字符中和覆盖常见码位（`\u200b-\u200f`、`\u202a-\u202e`、`\u2060-\u2064`、`\ufeff`），不处理 Unicode 同形字；citation snippet 只去表格脚手架行，不做语义摘要。
6. 阶段 2 边界：数值审计只覆盖 `is_table` 块，归一化依赖 `" | "` 与首列标签约定；预算按字符估算（前缀 103 字符上界），不保证模型实际 token 上限；相邻窗口去重仅对同块 `char_exact` 候选生效。`keep_table_whole` 已接入 Settings，`FINRAG_MAX_CONTEXT_CHARS<1` 启动失败。
