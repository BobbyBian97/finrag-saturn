# 切片改造方案 v2 复审报告（Agent1）

- 日期：2026-11-16
- 复审对象：`reports/chunking-agent2-plan.md`（v2，1522 行）、`docs/架构图-切片改造方案.drawio` / `.png`
- 前次意见：`reports/chunking-agent1-review.md`（5 P0 + 11 P1）
- 实测环境：`D:\workspace\AI-RAGFinance\finrag-saturn\.venv\Scripts\python.exe`，Python 3.13.1，Windows 10 19045
- 只读声明：未改动方案、源码、测试、架构图；仅新增本文件与临时目录核验脚本

## 结论

**APPROVED（通过，附 3 条实现前注意事项）**

- 5 个 P0 均有可实施设计，关键数字已用独立实现复现（不依赖 Agent2 脚本，见 §四）。
- 11 个 P1 均已落实或给出可接受的处理，无遗留 FAIL。
- 未发现新增阻塞项；新发现问题为伪代码不完整/验收措辞层面，Agent3 在编码阶段修正即可。

实现前注意事项（不构成阻塞，建议 Step 1-4 内先处理）：

1. **补齐伪代码字段与常量**：`_Draft` 缺 `data_char_*`/`header_char_*`/`title_char_*`/`unit_char_*`（§4.8 第 826-846 行），但 `_to_chunk` 声称由 `TablePiece` 透传（第 960 行）；`merge_cap`（第 929 行）与 `narrative_budget`（第 1165 行）未定义；`table_plan_uncertain` 回退分支的 `warnings` 未初始化（第 913-914 行）。按现文直接编码会出现 NameError/字段丢失。
2. **长 token 扩张耗尽需告警**：`_token_span_containing` 10 次扩展后返回 None，`split_windows` 不再追加 `protected_token_hard_cut`（第 587-609 行）。独立实测 9,001 字千分位 token、size=800 时产生 12 块、11 处 token 内部切点、0 warning，与第 101/666 行“病态超长 token 必须带 warning”不符。T-WIN-05 夹具须使用受保护形式（日期/金额/千分位），裸 20 位整数不在保护集。
3. **验收措辞与契约对齐**：§9 异步门“失败保留旧版本”（第 1370 行）与 §7.3 非原子替换（第 1232 行）冲突——只有解析阶段失败恢复旧版本，提交阶段删除旧切片后失败为 FAILED 且旧切片可能已失。`char_exact` 断言必须写成 `block_text[start:end].strip() == chunk.text`。DOCX TOC 区域退出条件应同时接受样式标题（`Heading 1..9`/`标题 1..9`），不能只认文本正则标题。

## 一、P0 逐项核验

| 编号 | 结论 | 证据 |
| --- | --- | --- |
| P0-1 数字/日期/金额/千分位保护 + 性能 | **PASS**（细节注意 2） | 按 §4.4/§4.5 从零独立实现（临时脚本 `agent1_rereview_sim.py`）：Apple 10-K 10,902,198 字符 → 17,197 块、最大块 800、34,394 个切点、77,716 个保护 token，切点落在 token 内部 **0**；耗时 0.602-0.682s（2 次）。无数字 10.9MB 0.976-1.070s；数字密集 10.9MB 0.909-1.232s。Agent2 sim 复跑为 0.646-0.923s，方案原记录 0.287-0.545s；均低于 2s 门槛。复杂度论证成立：每窗口步进 ≥size/2，句读扫描 ≤size，切点邻域初查 128 + 至多 10×cap，整体 O(n)。边界：窗口小于受保护日期时触发 `protected_token_hard_cut` 且块长 ≤size；200 字金额 token 不被切断；9,001 字 token 见注意事项 2。 |
| P0-2 `running_path/running_clause` 覆盖 PDF 逐页块 | **PASS** | 独立复现：250 页 PDF，逐块路径非空 340/711=47.8%，carry 709/711=99.7%（与方案一致）；page1 末路径 `('第三章 业务规则',)` 被 page2 首 chunk 继承。状态为 `chunk()` 局部变量（第 858-859 行），同 runner 连续处理文档 A 后文档 B 路径为空，无跨文档泄漏（sim 第 6 节）。PDF 页块、同页多标题、DOCX/HTML 表格块走同一 chunk 入口。 |
| P0-3 TOC 排除与长条款召回 | **PASS** | 真实 DOCX（483 非空段）：v2 `detect_heading` 候选 30，其中 `toc*` 样式 **0**（前次 60/30）；解析器跳过 31 段、正文 452 段、span 31、路径非空 30=96.8%、路径含目录 **0**。条款 DOCX：191 段、58 条款段（36 段 >60 字），识别 **58/58**；`split_sections` 带 clause 的 span 58/67。全语料 12 个 DOCX、2 个含“目录”，扫描未发现首个样式标题不被 `detect_heading` 识别的误跳案例（0 例）；仍建议退出条件接受样式标题（注意事项 3）。 |
| P0-4 `char_start/end` 与 `char_exact` 契约 | **PASS**（实现补丁 1） | §3.2/§4.6/§4.8/§5.6、测试与架构图字段一致：`char_start/char_end` 定义为源文本包络；`char_exact = block_text[start:end].strip() == chunk.text`（第 256 行）；`data/header/title/unit_char_*`、`fragment_spans`、`row_start/end`、`cell_part` 均有定义；明确禁止“行组单 span 还原”和行组锚点用于行级语义。表格合成文本、重复表头、合并块 `char_exact=False` 的语义完整。缺口仅为 `_Draft` 未承载表跨度字段（注意事项 1）。 |
| P0-5 `prefix_enabled` 运行时贯通与回滚 | **PASS** | 设计覆盖 `prefix_for`/`index_text`/`prompt_suffix`、`HybridIndex(prefix_enabled)` 的 `upsert`/`_load`、`build_qa_prompt`/`GroundedGenerator`、bootstrap/Container/Settings；`prefix_enabled=False` 时即使 anchor 有 `context_version=1` 也返回原文（T-CTX-06）；BM25 与 embedding 共用 `index_text`（T-CTX-07）；引用 snippet 仍为 `chunk.text`。回滚说明诚实：已持久化向量不会自动退回原文，需重建（§7.4）。残余见 §三 N4（prefix 关闭时的 floor 预算边界）。 |

## 二、P1 逐项核验

| 编号 | 结论 | 说明 |
| --- | --- | --- |
| P1-1 floor/预算 | **PASS**（附注） | `effective_chars(..., floor=64)`，有前缀预留时 `floor=0` 且受 `max_tokens*chars_per_token - reserve` 约束；默认 `window=min(800, 870)=800`、`table_budget=min(1275, 1400)=1275`。残余：prefix 关闭 + `chars_per_token=0.5` + `max_tokens=64` 时 floor=64 字≈128 token，超过 64 token 硬预算；现有校验仅在前缀开启时生效（见 N4）。 |
| P1-2 warnings 落点 | **PASS** | 仅写 `anchor.warnings` JSON；`sqlite_store.chunks.anchor TEXT` 已存在，无需 schema 迁移；去重 ≤3；`_finalize_anchor` 2048B 序列化硬限。 |
| P1-3 前缀 60/200 | **PASS** | `section_path` ≤4×40、`clause` ≤40、表头前缀 40/单位 20，总前缀 ≤100；T-CTX-02 对长表头做精确断言，`table_header` 字段仍可 200 字符。 |
| P1-4 基线 207 | **PASS** | `pytest tests --collect-only -q` = **207**；`tests/test_ingest_async.py` 673 行/25,829 B/14 测试；方案基线为 207，历史 202 仅出现在修订记录/Step 0 说明（“以实际输出为准”），未与 193 混用。 |
| P1-5 `_Draft.section` | **PASS** | `_Draft` 含 `section`/`section_path`/`clause`；续接规则保证 `test_protocols.py` 块 section="一" 仍为 "一"（第 900 行）。 |
| P1-6 `keep_table_whole=False` 回退 | **PASS** | 回退调用 `split_windows(size=p.size, overlap=p.overlap)`、anchor 不写表头字段。注意 `split_windows` 将 overlap 夹到 `size//2`（第 615 行），与旧行为在 overlap>size/2 时不完全一致；新 Settings 已拒绝该组合（第 1193 行），接受。 |
| P1-7 数值规范化 | **PASS** | 单元格换行/tab 归一化 + `|`→`｜` 单向转义；82K CSV 统一归一化后源/输出数值多重集均为 11,470，missing=0、extra=0；旧口径 missing=2，说明新口径未“只扣表头”。 |
| P1-8 测试分层 | **PASS**（附注） | 默认离线（假 loader、禁用真实 PDF/DOCX 解析）、语料/性能门 opt-in、skip 不计通过（§8.1）。T-HEAD-05/06 若引用真实 DOCX，建议改用已提交抽取文本夹具或放入 opt-in 语料门。 |
| P1-9 `cell_part` | **PASS** | 单行超限按 `cell_part=1..k` 拆分，`row_start=row_end=原行`，按 `(row, cell_part)` 可还原；表格块永不与正文合并。 |
| P1-10 表头措辞 | **PASS** | 统一为“首部含表头（标题行可选前置）”；drawio/PNG 与方案中“首行表头”出现 0 次；快速路径保证 880 字符表 1 块原样。 |
| P1-11 anchor p95 | **PASS** | 240 个代表性 anchor：p50=680B、p95=742B、p99=742B、max=772B（门槛 p95≤900B）；字段 cap 合成 anchor 2,566B → finalize 1,976B，warnings=`cell_split/header_truncated/anchor_truncated`，≤2048B 有硬保证。该测量使用 sim 的 title 60/source_uri 120 上限，比方案 80/200 更保守。 |

## 三、新增问题（均非阻塞）

- **N1 伪代码不完整（必须在编码前补齐）**：`_Draft`（第 826-846 行）无表跨度字段，`_to_chunk` 第 960 行却称“由 TablePiece 透传”；`_merge_fragments` 使用未定义的 `merge_cap`（第 929 行）；§5.6 使用未定义的 `narrative_budget`（第 1165 行）；`_table_drafts` 回退分支 `warnings += ...` 前未初始化、并以 `warnings=...` 占位（第 913-914 行），可能丢失 `piece.warnings`。
- **N2 长 token 扩张耗尽静默硬切**：独立构造 9,001 字千分位 token，size=800 → 12 块、11 处 token 内部切点、0 warning，违反第 101/666 行承诺；需在扩张耗尽分支返回“无法定位”并追加 `protected_token_hard_cut`。T-WIN-05 的“数字 token 长 20”有歧义：裸 20 位整数不受 `_PROTECTED_RE` 保护，独立测试被静默二分；夹具应写受保护形式。
- **N3 异步验收措辞冲突**：§9 第 1370 行“失败保留旧版本”与 §7.3 第 1232 行非原子替换不一致。实际语义应为：解析阶段失败恢复 base_status；提交阶段（已 `delete_document`）失败置 FAILED，旧切片可能丢失；验收门需按阶段分别措辞并记录风险。
- **N4 prefix 关闭时的 floor 预算**：前缀关闭时 Settings 仅校验 `max_tokens≥64`，允许 `chars_per_token=0.5`+`max_tokens=64`，`effective_chars` 因 floor=64 返回 64 字符（≈128 token），超硬预算。建议校验 `max_tokens*chars_per_token >= floor`（或 prefix 关闭时同样按 token 预算约束 floor），默认配置不受影响。
- **N5 TOC 区域退出条件偏窄**：DOCX 解析器只以文本 `detect_heading` 判定“首个正文标题”（第 981 行）。全语料未发现误跳（0/2 含目录文件），但样式标题应一并接受，避免“目录后第一个标题为样式标题”时继续跳过正文。

## 四、实测记录

环境：`.venv/Scripts/python.exe`，Python 3.13.1，Windows 10 19045；语料根 `D:/workspace/AI-RAGFinance/docs/测试资料`。

基线：

- `pytest tests --collect-only -q` → **207**；`test_ingest_async.py` 673 行/25,829 B/14 测试。
- `ruff check src` → 0 告警；`ruff check tests` → 311 个存量错误（306 E501、3 UP035、2 F401）。方案回归门只承诺 `ruff check src` 全绿，未误承诺 tests，正确。

独立复现（我按方案 §4.4/§4.5 从零实现，未复用 Agent2 脚本）：

| 项 | 结果 |
| --- | --- |
| Apple 10-K（10,902,198 字符，77,716 token） | 17,197 块，max=800，34,394 个切点，token 内部切点 0；0.602-0.682s |
| 无数字 10.9MB 合成 | 0.976-1.070s，max=800 |
| 数字密集 10.9MB 合成 | 0.909-1.232s，max≤800 |
| 边界：20 字日期/size=10 | 硬切 + `protected_token_hard_cut`，块长 ≤size |
| 边界：20 位裸整数/size=10 | 静默切分（不在保护集，佐证 N2 夹具问题） |
| 边界：200 字金额 token/size=800 | 0 内部切点，受保护 |
| 边界：9,001 字 token/size=800 | 12 块、11 内部切点、0 warning（N2） |
| PDF 250 页 | 逐块 340/711=47.8%；carry 709/711=99.7%；跨页继承成立 |
| DOCX 交易规则 | 483 段 → 候选 30、toc* 0；skip 31、body 452、span 31、with_path 30=96.8%、TOC 路径 0 |
| DOCX 条款附件 | 191 段、58 条款、36 段 >60 字；识别 58/58；clause span 58/67 |
| 全语料 DOCX TOC 扫描 | 12 个 DOCX，2 个含“目录”，误跳过风险 0 例 |

Agent2 sim 复跑输出（`agent2_revision_sim.py`，临时目录）交叉核对：

- Apple 0.646-0.923s、17,197 块、max 800、0 内部切点；无数字 1.031-1.086s；密集 0.947-1.134s。
- 82K CSV：82,542 字符/801 行 → 73 行组，max 1,274≤1,275；第 1 组 `char_exact=True`，第 2 组 `False` 且非源连续子串；数值多重集源=输出=11,470，missing=0、extra=0（旧口径 missing=2）。
- anchor：240 个，p50=680B、p95=742B、p99=742B、max=772B；合成 2,566B → finalize 1,976B。
- 异步隔离：文档 A 路径更新后，文档 B 首块路径为空。

差异说明：方案记录 Apple 0.287-0.545s，本机复跑为 0.602-0.923s，属机器负载差异；三组实现均 <2s，结论一致。PDF/DOCX/CSV 的关键数字均可复现。

## 五、架构图结论

**PASS。** `docs/架构图-切片改造方案.drawio` 与 PNG（6,603×4,084 RGBA，1.5x 导出）一致，抽查裁剪图文字清晰、可读。核对项：

- anchor 全字段：`strategy_version`/`context_version`/`block_index`/`block_kind`/`page_start`/`section_path`/`clause`/`char_start`/`char_end`/`char_exact`/`warnings`/`data|header|title|unit_char_*`/`row_start|end`/`cell_part`/`table_header|unit`。
- 三个回退开关：`STRUCTURE_ENABLE`、`CONTEXT_PREFIX_ENABLE`、`KEEP_TABLE_WHOLE`。
- 异步链路与阶段 2 的 P0-5/P0-6 节点（指向 `budget.py`、`GroundedGenerator/QAPipeline`、`IngestService.process`（删除前））。
- 表格措辞为“首部含表头（标题行可选前置）”，全图无“首行表头”。
- 无需要求补充的字段或流程。仅建议 Agent3 若在实施中改动字段名/流程，同步重导出 PNG。

## 六、给 Agent3 的注意事项

1. **先补结构再写测试**：为 `_Draft` 增加 `data_char_*`/`header_char_*`/`title_char_*`/`unit_char_*`（或 `table_spans` 字典），定义 `merge_cap`/`narrative_budget`（建议 `merge_cap = min(p.size*2, effective_chars(...))`），初始化并合并表格回退 warnings。用合成 `TablePiece` 断言表跨度透传、SQLite anchor round-trip、序列化 ≤2048B。
2. **长 token 测试**：使用受保护形式夹具（日期/金额/千分位），覆盖切点与 token 边界对齐、窗口小于 token、扩张耗尽；扩张耗尽必须产生 `protected_token_hard_cut`。不要用裸 20 位整数断言受保护。
3. **异步分阶段失败**：解析阶段失败恢复旧版本；提交阶段失败置 FAILED 并验证旧切片风险；假 store/indexer 分别在 load 与 upsert 抛错；保持现有 14 个异步测试全过。
4. **prefix on/off**：`index_text`/`prompt_suffix` 快照、引用仍取 `chunk.text`、T-CTX-06/07、bootstrap 注入；旧数据回滚需重建向量的文档说明要保留。
5. **预算边界**：`effective_chars` floor/预留、表格 1,275 字符与 `max_tokens=1024` 边界、合并块 ≤ max_tokens；补 prefix 关闭时的 floor 预算校验（N4）。
6. **解析器**：PDF 逐页 carry、DOCX TOC 跳过且正文保留（样式标题也退出 TOC 区）、HTML h1-h6、Excel sheet；默认套件使用抽取文本夹具，真实语料/性能门控 opt-in 且 skip≠pass。
7. **不变量**：warnings 去重 ≤3、anchor ≤2048B、`PRAGMA table_info(chunks)` 无新增列、既有 207 测试全绿；`char_exact` 一律按 `block_text[start:end].strip() == chunk.text` 断言。

## 七、残余风险

- Apple 性能基准本机波动（0.60-0.92s vs 方案 0.29-0.55s），但门槛 2s 余量充足；验收时应在同一机器记录。
- 合并块若按 `size*2` 达到 1,600 字符且叠加前缀，可能超 1,024 token 预算；须以 N1 的 `merge_cap` 修正兜底。
- 提交阶段非原子替换的旧切片丢失风险为现状继承，方案已明确记录；不在本期修复范围。
- P1-11 的 p95 使用比方案更严格的字段 cap 测得，结论偏保守；正式实现后应以真实 anchor 重测一次。

**签署：Agent1，2026-11-16，APPROVED。**
