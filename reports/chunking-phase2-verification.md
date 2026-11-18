# 切片 v2 阶段 2 实施与复验报告（P0-5 / P0-6）

- 日期：2026-11-17
- 范围：`chunking-agent2-plan.md` 阶段 2（P0-5 生成端预算、P0-6 接入前质量审计），以及阶段 1 遗留的 n-3（citation snippet）、n-4（chunk 级质量报告）、零宽字符中和、`keep_table_whole` 配置接入
- 结论：**阶段 2 已实施并通过全部验收门**；数值多重集在真实语料 39 个非 PDF 文件、24,293 chunks 上 `missing=0`；全量回归 **396 passed, 5 skipped**；未发现开放 BLOCKER/MAJOR
- 工作区：未提交 git（按约定）；`reports/` 与新增模块仍为未跟踪文件

## 1. 实施内容

### 1.1 P0-5 生成端预算（`core/generation/budget.py` 新增）

| 能力 | 实现 |
|---|---|
| 预算裁剪 | `fit_context` 按排名装入 hits，单条成本 = 原文 + 前缀预留（`PREFIX_RESERVE_CHARS=103`，仅前缀开启时）+ 定界符 8 字符 |
| 至少一条 | 首条超预算时只截断**渲染文本**（`split_windows` 数字守卫 + `…`），引用仍指向原 chunk；后续候选按预算停止 |
| 相邻窗口去重 | `dedup_overlap` 仅裁剪同文档、同 `block_index`、双方 `char_exact=True`、同 `section_path`/`clause` 的相邻非表格窗口；坐标重叠需文本后缀校验，另有 ≥8 字符文本兜底 |
| 管线接入 | `QAPipeline.__init__` 新增 `max_context_chars`/`context_prefix_enabled`，在 rerank/top_k 之后、`generator.generate` 之前调用 `fit_hits`；拒答判定只使用预算内 hits |
| 生成端渲染 | `GroundedGenerator.generate` 再调用 `fit_context` 得到 `render_texts`；`build_qa_prompt(material_texts=...)` 使用裁剪后文本，Citation/evidence 使用原 chunk |
| 编号对齐 | 裁剪后 hits 同时供提示词 `[n]` 与 `CitationBuilder` 使用，编号仍连续且一一对应 |

### 1.2 P0-6 接入前质量审计（`core/ingest/quality.py` 新增）

| 能力 | 实现 |
|---|---|
| 审计时机 | `IngestService.process` 在 `chunker.chunk` 之后、提交阶段快照/删除旧切片之前执行 |
| 数值多重集 | `numeric_multiset_from_rows` 为源/输出共用归一化：跳过空行与表标题/表头/单位，按 `" | "` 拆列并排除首列标签 |
| 回退窗口兼容 | 无 `table_header` 的窗口回退块首段可能是正文，`exclude_label=False` 统计全部单元格；修复了 JPM 10-K 缺失 `191` 的假缺失 |
| 阻断语义 | 数值缺失抛 `ChunkAuditError`（`IngestError` 子类）；重提走 `_record_parse_failure` 回滚到基准版本，旧切片/版本不动，`error_type=ChunkAuditError` 可查 |
| 非阻断告警 | `table_header_missing`、`section_coverage_low`、`repeated_labels`、`max_tokens_over_budget` 只写 warning |
| 持久化 | 审计摘要写入 `loaded.meta["chunk_audit"]`（解析产物，重提时清理）与 `DOC_UPLOAD` 审计 detail |
| 质量报告 | `CorpusService.quality_report` 新增 `chunk_quality`：审计文档数、chunks、表头缺失、数值失败/缺失总数、加权章节覆盖/正确率、warning 计数、逐文档明细 |

### 1.3 阶段 1 遗留项

| 项目 | 实现 |
|---|---|
| n-3 citation snippet | `CitationBuilder._snippet` 去掉与 anchor `table_title/table_header/table_unit` 完全相等的行、折叠空白、回退全文，并剥离零宽字符 |
| n-4 chunk 质量报告 | 由 P0-6 的 `chunk_quality` 覆盖（见 1.2） |
| 零宽字符 | `prompts._neutralize_material_text` 先移除 `\u200b-\u200f`、`\u202a-\u202e`、`\u2060-\u2064`、`\ufeff` |
| `keep_table_whole` | `Settings.chunk_keep_table_whole`（默认 true）→ `ChunkPolicy`；`.env.example` 新增 `FINRAG_CHUNK_KEEP_TABLE_WHOLE` |
| 预算配置校验 | `FINRAG_MAX_CONTEXT_CHARS` 默认 8000，校验 `<1` 启动失败 |

### 1.4 涉及文件

```text
新增  src/finrag_saturn/core/generation/budget.py
新增  src/finrag_saturn/core/ingest/quality.py
修改  src/finrag_saturn/core/pipeline.py
修改  src/finrag_saturn/core/generation/answer.py
修改  src/finrag_saturn/core/generation/prompts.py
修改  src/finrag_saturn/core/generation/citations.py
修改  src/finrag_saturn/core/exceptions.py
修改  src/finrag_saturn/services/ingest_service.py
修改  src/finrag_saturn/services/corpus_service.py
修改  src/finrag_saturn/config.py
修改  src/finrag_saturn/bootstrap.py
修改  .env.example / README.md
新增  tests/test_generation_budget.py（6）
新增  tests/test_chunk_quality.py（7）
修改  tests/test_config.py / tests/test_generation.py
修改  scripts/chunking_acceptance_probe.py（新增 chunk_audit 聚合）
```

## 2. 验收证据

| 门 | 命令 | 实测 | 判定 |
|---|---|---|---|
| 全量回归 | `pytest tests -q` | **396 passed, 5 skipped, 1 warning in 601.51s**；skip 为 opt-in 语料/性能门 | 通过 |
| Lint | `ruff check src scripts/chunking_acceptance_probe.py tests/test_generation_budget.py tests/test_chunk_quality.py` | **All checks passed** | 通过 |
| 语料门 | `FINRAG_CORPUS_DIR=... pytest tests/test_chunking_corpus.py -q` | **3 passed in 190.64s** | 通过 |
| 性能门 | `FINRAG_PERF_TESTS=1 pytest tests/test_chunk_tokens.py tests/test_chunk_headings.py -q` | **21 passed in 6.67s** | 通过 |
| 契约门 | `scripts/chunking_acceptance_probe.py --pdf` | 39 个非 PDF 文件 **24,293 chunks**：v2 **100%**，anchor p95 **505B**/max **929B**，>2048B **0**，warnings>3 **0**，非法 span/包络 **0** | 通过 |
| 生成预算门 | `tests/test_generation_budget.py` | 预算裁剪、至少一条、首条超限仅截断渲染、相邻同窗去重、去重后计费、citation 不截断、pipeline 先裁剪 6 项全过 | 通过 |
| 接入审计门 | `tests/test_chunk_quality.py` + 探针 | 真实语料 39 文件 **numeric_failed_documents=0**、`numeric_missing_total=0`、`tables_without_header=0`；篡改数值重提失败且旧切片保留 | 通过 |
| CSV 数值门 | 探针 `csv` | 9 个 CSV（8 数据 + 清单）**299 chunks**，max 1,274，表头逐块重复，missing/extra **0** | 通过 |
| PDF/结构门 | 探针 `pdf` / `html` | 三一重工 650 chunks，page≥2 carry **648/649=99.85%**，页级 248/249；HTML+HTM **21 文件 6494/6588=98.57%**，路径正确率 **100%**；DOCX 路径正确 **145/170=85.29%** | 通过 |

### 2.1 真实语料审计分布

- 审计覆盖 39 个非 PDF 文件、24,293 chunks。
- 数值：expected = found，缺失 0；表头缺失表格 0。
- 告警（非阻断）：20 个文件触发 `section_coverage_low`，2 个文件触发 `repeated_labels`；无 `numeric_missing`、无 `table_header_missing`。
- 低覆盖主要由 10.9MB 纯文本 `Apple-10-K-2026-full-submission.txt`（17,233 chunks，纯文本无标题结构）和短公告页眉/导航块造成，符合“覆盖不足只告警、不阻断”的设计。

### 2.2 新测试覆盖点

- `test_fit_hits_respects_budget_and_keeps_at_least_one`
- `test_dedup_overlap_trims_only_adjacent_same_window`
- `test_fit_context_uses_deduped_text_for_budget`
- `test_citation_snippet_skips_table_scaffolding`
- `test_generator_budget_truncates_render_not_citation`
- `test_pipeline_applies_budget_before_generator`
- `test_numeric_normalizer_excludes_label_column_on_both_sides`
- `test_window_fallback_counts_first_cell_as_body`
- `test_audit_passes_for_table_with_repeated_header`
- `test_audit_detects_missing_numeric`
- `test_audit_warns_without_header_but_does_not_block`
- `test_ingest_records_chunk_audit_and_quality_report`
- `test_audit_failure_keeps_old_chunks_on_reingest`
- `test_prompt_strips_zero_width_characters_from_material`

## 3. 复现命令

```bash
.venv/Scripts/python.exe -m pytest tests -q
.venv/Scripts/python.exe -m ruff check src
FINRAG_CORPUS_DIR="D:/workspace/AI-RAGFinance/docs/测试资料" \
  .venv/Scripts/python.exe -m pytest tests/test_chunking_corpus.py -q
FINRAG_PERF_TESTS=1 .venv/Scripts/python.exe -m pytest \
  tests/test_chunk_tokens.py tests/test_chunk_headings.py -q
.venv/Scripts/python.exe scripts/chunking_acceptance_probe.py --pdf
```

`chunk_audit` 聚合已加入探针 `contract.chunk_audit`；`/api/v1/documents/quality` 的 `chunk_quality`
可在线查看同口径的生产聚合（来自已索引文档 `meta["chunk_audit"]`）。

## 4. 残余风险与边界

1. 数值审计只覆盖解析器标记为 `is_table` 的块；表格未被识别为表格时不会进入数值多重集校验。
2. 归一化依赖 `" | "` 单元格分隔与“首列是行标签”的约定；非表格正文中的数字不参与审计，重复表头/标题只按完全相等行剔除。
3. 分支判断基于 `char_exact=True` 的相邻窗口；跨章节、非相邻候选或坐标缺失时不裁剪重叠，可能重复占用预算。
4. 预算按字符数估算，前缀按 103 字符上界预留；与实际 tokenizer 计数存在偏差，超长首条仅裁剪提示词文本，不保证模型 token 上限。
5. 审计在内存中对整篇文档的切片与源表行做多重集比较；超大文档会带来额外内存/耗时（当前在删除旧切片前执行，失败不损害旧版本）。
6. 章节覆盖告警对无标题纯文本与短公告噪声较大（本语料 20 个文件告警），当前按设计不阻断；若产品要求以覆盖率为准，应改为按文档类型设定阈值。
7. 零宽剥离仅覆盖常见 Unicode 码位，不处理同形字；citation snippet 只去除表格脚手架行，不做语义摘要。
