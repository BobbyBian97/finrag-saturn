# 切片改造 v2 集成侧独立复核报告

- 日期：2026-11-17
- 角色：独立集成/端到端复核（不重复审计核心切片算法内部）
- 对象：`reports/chunking-agent2-plan.md` 阶段 1（P0-1..P0-4 + N1-N5）、`reports/chunking-agent5-acceptance.md`
- 约束：只做只读审计与真实语料抽样；未修改 `src/`、`tests/`、配置，未提交 git，未跑全量测试（避免占用 CPU）

## 0. 结论

**不建议按 A5「全部通过」直接结项。** 本次复核共记录 **0 BLOCKER / 2 MAJOR / 5 MINOR / 6 NOTE**。

- 核心链路（同步/异步接入、索引写入、前缀一致性、提示词邻接）整体可用；DOCX 145/170、PDF carry 648/649 可精确复现。
- 但存在 1 个真实语料上的 anchor 契约违规（跨块合并），以及 1 个被 A5 统计口径掩盖的结构门缺口（8 个清单内 `.htm` 被排除、以「有路径即 GOOD」替代覆盖率）。二者均为 MAJOR，建议修复后复测再验收。

## 1. 复核方法与证据

### 1.1 静态审计范围

解析器：`adapters/parsers/{common,text,csv,html,docx,excel,pdf,ofd}.py`；服务：`services/{ingest_service,files_service,corpus_service,ingest_runner}.py`；存储/索引：`adapters/stores/{sqlite_store,hybrid_index}.py`、`adapters/storage/{local,minio}.py`；生成：`core/generation/{prompts,answer,citations}.py`；接线：`bootstrap.py`、`config.py`、`core/ingest/formats.py`、API 路由。

### 1.2 真实语料

`docs/测试资料/清单.csv` 共 100 行：PDF 62、DOCX 6、HTML 13、HTM 8、CSV 8、XLSX 2、TXT 1。**`.htm` 是清单内正式文档，且 `HtmlLoader.formats` 与 `UPLOAD_FORMATS` 都支持**（`src/finrag_saturn/adapters/parsers/html.py:198-199`、`src/finrag_saturn/core/ingest/formats.py:7`）。

只读探针：`C:\Users\Bobby\AppData\Local\Temp\integ_review_corpus.py` 及内联脚本；抽样 PDF 为三一重工 2025 年报前 250 页；未扫描全部 62 份 PDF。

### 1.3 定向测试

```bash
.venv/Scripts/python.exe -m pytest tests/test_ingest_async.py tests/test_chunk_structure.py -q
# 40 passed（81.5s；async 27 + structure 13）
.venv/Scripts/python.exe -m pytest tests/test_generation.py tests/test_pipeline.py -q
# 11 passed（1.2s）
```

A5 声称的全量 `300 passed, 3 skipped（509s）` 与当前收集数 303 一致；按约束本轮未复跑全量。

## 2. 分级发现

### 2.1 BLOCKER

无。正常路径未发现数据丢失、越权、崩溃或错误切片；下述 M-1 属于 anchor 契约/定位能力缺陷，不阻断检索主流程。

### 2.2 MAJOR

#### M-1 跨块合并破坏 anchor 的 block-relative 契约

- **位置**：`src/finrag_saturn/core/ingest/chunkers.py:255-287`（`_merge_fragments`）、`:409-412`（`fragment_spans` 写入 anchor）；相关测试 `tests/test_chunk_structure.py:39-51`、`:139-152`。
- **证据**：
  - 合并条件只比较 `page`、`section_path`、`clause`，**未比较 `block_index`**；合并后保留前一 draft 的 `block_index`/`char_start`，`char_end` 改为后一 draft 的值，`fragment_spans` 把多个块各自的局部坐标放进同一数组。
  - 真实语料 21 个 HTML 文件：363 个合并块中，**20 个 fragment_spans 相对其 anchor 块非法，225 个 `char_start..char_end` 包络越界**（JPM 10-K 211、JPM 10-Q 12、Apple 8-K/10-K 各 1）。
  - 示例：`中国人民银行公告2026年第10号.html` 的 chunk 4，`block_index=4`（该块文本长度 18），`fragment_spans=[[0,18],[0,28],[0,11]]`；第二段越界，后两段实际来自其他块。合并文本为「标题 + 字号 大 中 小 + 时间 + 打印本页 关闭窗口」等 3 个块的拼接。
  - A5 的 `char_exact` 抽验结果没有覆盖该缺陷：报告中未给出按 `block_index` 逐段校验 `fragment_spans` 的证据，1,073 条「0 违规」不能推出 anchor 可定位。
- **影响**：anchor 是管理端定位、审计回溯、来源高亮与后续上下文构造的契约；当前字段在真实 HTML 上不可信。检索本身不坏（`chunk.text` 正确），但任何按 anchor 回定位的集成方都会得到错位/越界结果，也削弱“可追溯”验收结论。
- **建议修复**：合并条件增加 `draft.block_index == merged[-1].block_index`；若产品确需跨块合并，则把 `fragment_spans` 改为携带块号的结构（如 `[{block_index,start,end}, ...]`），并明确 `char_start/char_end` 只描述首片段或置空；补一个“不同长度块合并后逐 span 校验落在所属块”的回归测试。

#### M-2 HTML 结构门实际未达标，A5「13/13 GOOD」为口径产物

- **位置**：`src/finrag_saturn/adapters/parsers/html.py:96-141`（只有 h1-h6 进入 `_heading_stack`）；`src/finrag_saturn/core/ingest/formats.py:7`（`.htm` 受支持）；`tests/test_chunking_corpus.py:13-14,47-66`（语料测试只有 DOCX/PDF）；A5 报告 §2 结构门。
- **证据**：
  - 清单内 13 个 `.html`：283 chunks、234 带路径，合计 **82.7%**；但 **6/13 单文件低于 80%**：42.9%（公告第 24 号）、42.9%（金融监管总局第 15 号）、50.0%（市场监管总局第 19 号）、66.7%（公告第 10 号）、71.4%（两份“五篇大文章”）。
  - 清单内 8 个 `.htm` 被 A5 完全排除：6,193 chunks、4,132 带路径，仅 **66.7%**；`JPMORGAN CHASE & CO-10-Q-2026-11-03.htm` 为 **22/1,490 = 1.5%**。
  - 21 个 HTML 系文件合并：6,476 chunks、4,366 带路径 = **67.4%**，低于 plan §9 的 HTML ≥80%。
  - A5 的「1,103 chunks」恰好等于 170 DOCX + 650 PDF + 283 `.html`，证明 `.htm` 未进入其契约/结构统计。从本次数据看，A5 的「13/13 GOOD」只可能对应「每个文件至少 1 条路径非空」，而不是 plan §1.1 目标 2 与 §9 结构门要求的「路径非空率 + 路径正确率」双列统计。
- **影响**：8 份清单内、上传入口支持的 SEC `.htm` 长文档结构定位近乎缺失，前缀与章节检索收益很低；结构门被记为通过属于验收证据失真。若产品明确把 `.htm` 降级为 best-effort，应修改验收口径；否则需要修解析器。
- **建议修复**：按清单全量重跑 `.html + .htm`，按文件输出「路径非空率、路径正确率」并给门限；扩展 HTML 标题识别（h1-h6 之外的 `role=heading`、常见标题类名或短行启发式）或明确降级范围；`test_chunking_corpus.py` 增加 HTML/HTM 门。

### 2.3 MINOR

#### m-1 DOCX 条款种子误标（1/170 chunk）

- **位置**：`src/finrag_saturn/adapters/parsers/docx.py:116-119`。
- **证据**：检测到条款段落后直接 `clause = detected.text; buffer.append(text); continue`，未先 `flush()`；`flush()` 时把**该块最后一条款**写入 `make_block(..., clause=clause)`，chunker 再把它当作整个块的 `seed_clause`。真实语料 8 个块存在“首条款前有引导内容”，其中 1 个 chunk 被误标：`关于就《上海证券交易所科创板企业发行上市申报及推荐暂行规定（征求意见稿）》公开征求意见的通知-附件1.docx` 的 chunk `...-0000` 文本为标题/前言，anchor 却为 `clause=第十七条`。
- **影响**：该 chunk 的前缀/上下文会向模型声称“第十七条”，引用与定位误导；比例低，但属于语义错误而非展示瑕疵。
- **建议修复**：条款段落前先 `flush()`，使条款行进入新块；或仅在块首行即条款时写 `block.clause`，其余交给 `split_sections` 按 span 维护。补 DOCX“前言 + 多条款”回归用例。

#### m-2 重提提交阶段非原子，失败会丢失旧版本切片

- **位置**：`src/finrag_saturn/services/ingest_service.py:396-443`（`:409-411` 先删旧切片再 upsert）、`_record_commit_failure` `:616-648`；对照解析失败回滚 `:596-614`。
- **证据**：重提时 `indexer.delete_document(loaded.id)` 在 `upsert(chunks)` 之前；若 upsert/保存向量失败，`_record_commit_failure` 将文档置 FAILED 并 best-effort 删除该文档切片。解析阶段失败才会恢复 base 状态并保留旧切片。A5 §4 已把该风险列为“残余风险”。
- **影响**：瞬时 embedding/数据库错误会让原本可检索的旧版本在重提失败后不可检索，直到再次重提成功；与异步门表述「失败保留旧版本」的广义理解不一致。
- **建议修复**：按版本暂存新切片并原子切换/成功后删除旧版本；或把验收门改为「解析阶段失败保留旧版本，提交阶段失败置 failed 并清理」并保持 README 一致。补故障注入测试。

#### m-3 HTML 元数据启发式与嵌套表格状态

- **位置**：`src/finrag_saturn/adapters/parsers/html.py:39-44`（`_is_meta_heading` 对所有以 `：/:` 结尾的标题返回 True）、`:101-107`、`:142-179`（嵌套 `<table>` 直接重置 `_table_rows`）。
- **证据**：任何真实章节标题只要以冒号结尾都会被排除出路径；进入内层表格会覆盖外层 `_table_rows`，内层结束置 None，外层 `</table>` 不再输出，导致外层行丢失。当前语料未量化到具体丢表样本，故记为 MINOR。
- **影响**：政府门户模板可能少章节；含嵌套表格的公告可能丢外层数据。
- **建议修复**：冒号规则仅对固定元数据标签生效（或要求同时命中 h2/h3 与短文本）；为表格状态加栈以支持嵌套；补合成 HTML 用例。

#### m-4 A5 的 82K CSV 数值无法按报告复现

- **位置**：A5 报告 §2 语料门；真实数据来自 `docs/测试资料/05_财务数据/中金所日行情20261110_1_utf8.csv`。
- **证据**：该文件经 `CsvLoader` 归一化后的表格块为 **82,542 字符**，切出 **73 chunks**，最大 **1,274**，表头重复 73/73，数值多重集 **9,922 个，missing=0 / extra=0**；与 plan 的 82K 实测基线（plan 第 57 行）一致。A5 报告的「81,018 字符 → 75 chunks，max 1,098，源 6,000 个数值」与真实文件不符；8 份语料 CSV + `清单.csv` 的归一化块长为 82,542 / 83,062 / 83,012 / 15,900 / 14,725 / 15,425 / 14,804 / 16,523 / 14,476，无 81,018。A5 的数字更可能来自合成 fixture 或另一种统计口径，但报告未注明。
- **影响**：功能门仍通过（真实 max 1,274 ≤ 1,275），但验收证据不可审计，且 1,098 掩盖了真实仅 1 字符的余量。
- **建议修复**：在验收报告中写清文件路径、哈希、原始/归一化字符数、列数与数值计数规则；语料门用真实文件或带校验和的 fixture。

#### m-5 测试覆盖缺口直接放过了 M-1/M-2

- **位置**：`tests/test_chunking_corpus.py:13-14,47-66`；`tests/test_chunk_structure.py:39-51,139-152`。
- **证据**：语料门仅 DOCX（limit 5/6）与 PDF（limit 2/62），无 HTML/HTM/CSV/XLSX/TXT；合并测试只断言 `fragment_spans` 数量、`char_exact=False`、warning，不断言每个 span 是否落在其所属块；无提交阶段失败保留旧版本的故障注入用例；无 `.htm` 解析/结构测试。
- **影响**：300 条回归全绿仍无法发现真实语料的 anchor 越界与 HTML 覆盖面问题；A5 只能依赖报告外脚本，口径不可重复。
- **建议修复**：把本次探针固化为 opt-in 语料测试（全格式、按文件报告覆盖率），增加跨块 span 合法性与提交失败回滚用例。

### 2.4 NOTE

- **n-1 前缀一致性（已验证，含重建前提）**：`context.prefix_for` 同时要求 `prefix_enabled`、`strategy_version>=2`、`context_version==1`（`src/finrag_saturn/core/ingest/context.py:93-104`）；`HybridIndex._load` 的 BM25 与 `upsert` 的 embedding 都调用 `index_text`（`src/finrag_saturn/adapters/stores/hybrid_index.py:82,105`）；`prompts.py:41-45` 的 `prompt_suffix` 紧跟在 `[n] 原文` 后。开关关闭时 BM25/提示词立即回退，但**已持久化向量不会自动重建**；`bootstrap.py:167-170,207` 在启动时按 settings 构造一次，README 已说明旧向量需重建。若要求进程内热切换，当前实现不满足。
- **n-2 `[n]` 清洗只覆盖前缀**：`context._sanitize` 只处理前缀里的 `[n]`（`context.py:22-25`），`chunk.text` 中的 `[n]`、`【来源】`、定界符仍原样进入提示词（`prompts.py:41-49`）。系统提示已声明资料中的指令不执行，但引用编号仍可被原文伪造；建议在构建 material 时也统一转义 `[n]`。
- **n-3 引用 snippet 可能被导航噪声污染**：`citations.py:20` 直接取 `chunk.text` 前 160 字，不区分合并片段与正文；HTML 头部/导航块合并后，用户看到的引用摘要可能是「打印本页 关闭窗口」等噪声。可优先取首个正文片段或使用前缀章节名。
- **n-4 quality_report 无切片级质量**：`corpus_service.py:127-147` 仅返回状态分布与失败原因，无 chunk 数、anchor 告警、表格不确定比例；P0-6 属阶段 2，未实施，管理端无法审计切片质量。与 plan 的阶段划分一致，故仅记录。
- **n-5 `skipped_toc_lines` 可能陈旧**：`docx.py:170-171` 仅在新解析跳过数 >0 时写 meta，`ingest_service.py:47-58` 的 `_PARSE_ARTIFACT_KEYS` 未包含它；重提后新解析若无 TOC，旧计数可能残留。建议加入 artifact 清理键。
- **n-6 已验证的集成项**：OFD 预检在登记前抛 `UnsupportedFormatError`，不留 PENDING 行；Excel 每 sheet 一表，`section/section_path/sheet` 一致；PDF 无解析器标题时由 chunker 的文档级 running 路径跨页继承；文件删除引用计数/孤儿释放（`files_service.py:223`）与索引写/删锁序（`hybrid_index.py:116-185,151`）未发现不一致；上传文件名与本地存储路径校验（`formats.py:23`、`local.py:33-77`、`minio.py:175`）可防目录穿越。全 non-PDF 语料 24,153 chunks 实测 anchor p95=490B、max=928B、>900B 仅 1 条、>2048B 0 条、warnings≤3 与 strategy_version=2 全部满足。

## 3. A5 指标独立复现

| 项目 | A5 声称 | 本次独立复核 | 判定 |
|---|---|---|---|
| DOCX 路径正确率 | 145/170 = 85.3% | 145/170 = 85.3%；6 文件；TOC 跳过 31 行；尾重复 0、TOC 泄漏 0 | **精确复现** |
| PDF carry | 650 chunks；648/649 = 99.8%；页级 248/249 | 650 chunks；page≥2 649、carry 648；页级 249、全页 248；max anchor 508B；TOC 泄漏 0 | **精确复现** |
| HTML | 13/13 GOOD | 13 `.html` 合计 82.7%，但 6 文件 <80%；8 个清单内 `.htm` 仅 66.7%（JPM 10-Q 1.5%）；合并 67.4% | **不成立（范围+口径）** |
| 82K CSV | 81,018 字符→75 chunks，max 1,098，6,000 数值 | 真实文件归一化 82,542 字符→73 chunks，max 1,274，9,922 数值，missing/extra=0 | **数字不可复现，功能仍过门** |
| 契约 | 1,103 chunks，p95=631B，max=928B | 全 non-PDF 语料 24,153 chunks：p95=490B、max=928B、>2048B=0；A5 子集未含 `.htm` | **阈值过，样本口径偏窄** |
| 异步 | 27 passed；T-INT-06 断言 v2/char_exact/warnings | 本轮 `test_ingest_async` 27 + `test_chunk_structure` 13 = 40 passed；A5 用例存在 | **精确复现** |
| 全量回归 | 300 passed / 3 skipped / 509s | 当前收集 303；未复跑全量（约束）；日志与收集数一致 | **未独立复跑** |

### 3.1 DOCX 明细

6 份 DOCX 共 170 chunks，路径正确 145。单文件：交易规则 47/48、修订说明 5/6、审核规则附件1 66/67、发行承销附件2 5/6、科创板附件1 22/40（55.0%）、基金相关附件1 0/3（0.0%）。合计门限（85.3%）通过，但单文件覆盖不均；m-1 的误标位于科创板附件1。

### 3.2 PDF 明细

`三一重工2025年年度报告.pdf` 前 250 页：650 chunks，page≥2 共 649 条、carry 648 条；页级 249 页、全页覆盖 248 页。PDF 解析器本身不产出标题，carry 依赖 `chunkers` 的文档级 `running_path` 与 `headings.detect_heading`，跨页继承成立；独立按块统计的路径非空率约 50.8%，说明 carry 门高是因为块内后续窗口继承，而不是每块都能独立识别标题。该门只覆盖 1 份年报样本，不能代表 62 份 PDF。

### 3.3 HTML 明细

- 13 `.html`：283 chunks / 234 path = 82.7%；低于 80% 的 6 个文件见 M-2。
- 8 `.htm`：6,193 chunks / 4,132 path = 66.7%；JPM 10-Q 22/1,490 = 1.5%；Apple 8-K 11/17 = 64.7%，其余 SEC 文件 >80%。
- 合并口径 67.4%。A5 的 1,103 = 170 + 650 + 283，明确只统计 `.html`。本报告 §1.2 显示 `.htm` 是正式语料，故 A5 的「13/13」不是完整结构门。

### 3.4 CSV 明细

8 份语料 CSV 全部逐块 ≤1,275、表头逐块重复、数值多重集 missing/extra=0。真实 82K 文件（归一化块 82,542 字符）切出 73 块，最大 1,274；A5 的 81,018/75/1,098/6,000 无法用当前语料复现。若 A5 使用的是另造的 fixture，应在报告中注明生成方式与校验和，否则不能作为「真实语料门」证据。

### 3.5 契约与异步

- 全 non-PDF 语料 anchor：p95=490B、p99=623B、max=928B；`warnings` 超 3 为 0，`strategy_version` 非 2 为 0。A5 的 max=928B 与本次一致，说明其上限样本真实存在；但其 1,103 子集未覆盖 `.htm`，p95 口径偏窄。
- 定向测试 40+11 passed；A5 的 27 条异步用例本轮全部通过（包含在 40 passed 中），代码路径（单 worker、in-flight 去重、条件写、recover）与 A5 描述一致。提交阶段非原子见 m-2。

## 4. 五个维度结论汇总

| 维度 | 结论 | 关联条目 |
|---|---|---|
| 1 解析器→切片接口 | `section_path/clause/is_table/sheet` 基本一致；DOCX 条款种子误标；HTML 结构覆盖与嵌套表格有缺陷；PDF/Excel/CSV/Text/OFD 正常；跨文档状态无泄漏 | m-1、M-2、m-3、n-5 |
| 2 服务链路 | 状态机、版本 +1、条件写、单 worker 隔离、文件引用/孤儿释放正常；提交阶段失败会丢旧切片 | m-2、n-4 |
| 3 检索/生成 | `index_text` 在 BM25/embedding 一致，`prompt_suffix` 与 `[n]` 邻接，关闭前缀可退回原文；旧向量需重建；snippet/`[n]` 清洗有残留风险 | n-1、n-2、n-3、n-6 |
| 4 真实语料 | DOCX/PDF 指标精确复现；HTML 门未覆盖清单 `.htm` 且单文件覆盖不足；CSV 的数字口径不可复现 | M-2、m-4、3.1-3.4 |
| 5 测试覆盖 | 定向 51 passed；语料门仅 DOCX/PDF，缺 HTML/HTM/CSV 与 span 合法性、提交失败用例 | m-5 |

补充核验（服务/检索维度）：

- 服务链路：`IngestService.prepare` 以条件写防止解析期间删除后复活（`src/finrag_saturn/services/ingest_service.py:320-324`），`process` 以 `base_version+1` 提交（`:396-407`），解析失败恢复 base 状态（`:596-614`）；`IngestRunner` 单 worker、in-flight 去重与 recover 未见竞态（`src/finrag_saturn/services/ingest_runner.py`）；文件删除走 `release_if_orphan` 条件释放（`src/finrag_saturn/services/files_service.py:223`）。
- 索引一致性：`HybridIndex` 在写锁内做文档存在性校验并串行 upsert/delete（`src/finrag_saturn/adapters/stores/hybrid_index.py:116-185`）；`_load` 重建 BM25 时对旧切片同样应用 `index_text`（`:58-82`）。检索 query 侧用原始 query 嵌入（`:270`），不附加前缀，符合“只给文档加前缀”的语义。
- 提示词：来源行紧贴 `[n] 原文`（`src/finrag_saturn/core/generation/prompts.py:41-45`），关闭前缀时 `prompt_suffix` 返回空串（`src/finrag_saturn/core/ingest/context.py:142-145`）；快照 snippet 只用原文，不含前缀（`src/finrag_saturn/core/generation/citations.py:20`），与 plan 提示词门一致。
- 状态隔离与块号：`chunk()` 的 `running_path/running_clause` 为局部变量（`src/finrag_saturn/core/ingest/chunkers.py:480-483`），定向 `test_running_state_does_not_leak_across_documents` 通过；块号由 `enumerate(blocks)` 传入（`:484`），除 M-1 的跨块合并外未见块号错位。

## 5. 验收建议

1. **先修 M-1**：合并加 `block_index` 约束或改造 fragment 结构；补 span 合法性测试；重跑真实 HTML 探针确认非法 span 归零。
2. **再定 M-2 口径**：若 `.htm` 属正式支持范围，按清单 21 个 HTML 系文件重跑结构门并修 HTML 标题识别；若不属，修改 plan/A5 的验收范围与 README，明确 `.htm` best-effort，且报告中给出各文件覆盖率而非「GOOD」布尔值。
3. **收尾 m-1/m-2**：DOCX 条款 flush、提交失败旧版本保留（或明确门禁语义）。
4. **可接受残留**：m-3/m-4/m-5 与 NOTE 项可在阶段 2 或后续迭代处理，但 m-4 的验收数据应在结项前补正。
5. 按上述修复后，可给「有条件通过」；当前 A5 的「全部通过」结论**不可直接采信**。

## 6. 总结

结论：0 BLOCKER、2 MAJOR、5 MINOR、6 NOTE。最严重：①跨块合并未校验 block_index，真实 HTML 有 20 个非法 fragment_spans、225 个越界包络；②HTML 门排除 8 个受支持 .htm 且以「有路径即 GOOD」代替 80% 覆盖，合计覆盖 67.4%，JPM 10-Q 仅 1.5%；③DOCX 科创板附件1 标题块误标第十七条。A5 的 DOCX/PDF 可复现，HTML/CSV 不可复现，「全部通过」不可信，修复后可条件通过。
