# 切片改造方案交叉评审（Agent1 → Agent2）

- 评审对象：`reports/chunking-agent2-plan.md`（1206 行）、`docs/架构图-切片改造方案.drawio` / `.png`
- 评审基线：`feature/admin-dev` 未提交工作区；未做任何源码/测试/方案/图的写入，仅本文件落盘
- 复现环境：`.venv/Scripts/python.exe`；只读临时脚本 `C:\Users\Bobby\AppData\Local\Temp\agent1_review_sim.py`（不在仓库内）；语料 `D:\workspace\AI-RAGFinance\docs\测试资料`（100 份）
- 基线实测：`pytest tests --collect-only` 收集 **202** 项；全量 `pytest tests -q` 为 **202 passed, 1 warning in 369.18s**；`ruff check src` 为 `All checks passed!`（ruff 0.17.3）

## 1. 评审结论

**CHANGES_REQUESTED**

方案的分层方向正确（tokens/headings/windows/tables/context 拆分、anchor 只进 JSON、默认值保持 800 窗口与 880 表格兼容），但按当前文字**无法通过其自设的验收门**，且存在会让 Agent3 直接实现出错误数据的契约矛盾。共 **5 个 P0**、11 个 P1、约 12 个 P2。

P0 摘要：

| ID | 问题 | 直接后果 |
|---|---|---|
| P0-1 | `split_windows` 每窗口全量扫描保护区间，性能声明 O(n) 不成立 | 10.9MB 语料全量约 98s（平方外推约 490s），2s 性能门不可达 |
| P0-2 | PDF 按页重置标题栈，跨块不携带 | 年报 PDF 结构覆盖仅 48.3%，低于 60% 门 |
| P0-3 | TOC 制表符行误判为标题；长条款行不识别 clause | 真实法规 DOCX 60 个标题中 30 个是 TOC；条款召回为 0 |
| P0-4 | 表格行组 `char_start/char_end` 与 `chunk.text` 语义冲突 | 行组文本含重复表头，非连续源切片；anchor 无法定位原文 |
| P0-5 | 前缀回滚只写 `anchor.context_version`，运行期不读配置 | 关闭 `CONTEXT_PREFIX_ENABLE` 后旧 chunk 仍加前缀/来源行，回滚声明失效 |

另需更正两个输入前提：

1. `tests/test_ingest_async.py` **存在**（14,770 B、407 行，2025-11-16 21:15），并非缺失；其中两处直接使用 `ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)`（第 115、151 行），方案 §7.1 的引用有效。
2. 仓库基线是 **202** 项测试，不是方案第 4/48/1084/1152 行反复引用的 193；验收门若写“193 + 新增测试”会与事实冲突。

## 2. P0（阻断，必须先改方案）

### P0-1 性能门不可达：每窗口全量扫描保护区间，O(n) 声明错误

- 位置：方案 §4.5（L432-521，伪代码 L474-520、复杂度声明 L521）、§1.1 L49、§8.2 T-TOK-03/PERF-01、§9 性能门 L1087
- 问题：
  - 伪代码在**每个窗口**执行 `for s, e in spans` 两次（数字守卫、overlap 守卫），复杂度是 `O(windows × spans)`，不是 L521 所称“每段一次 finditer + 指针扫描，总 O(n)”；“游标优化（可选）”实际是**必需**。
  - 即便去掉 spans 扫描，逐字符句读回退循环与全量 `finditer` 也超过 2s。
- 证据（`agent1_review_sim.py`，逐行实现方案伪代码）：
  - Apple 10-K（10,902,198 字符）：保护区间 **77,716** 个；仅 `protected_spans` 一次 `finditer` 就 **8.761s**。
  - `split_windows`：5% 样本 1.08s / 7,129,937 次区间检查；10% 样本 5.28s / 31,637,163 次；20% 样本 **19.56s / 121,150,724 次**；按线性外推全量约 **97.8s**，按平方外推约 **489.1s**。
  - 无数字合成文本（`"第一句话。"*2_180_440`，10,902,200 字符，0 个保护区间）全量 `split_windows` 仍需 **3.6s**，已超 2s。
  - T-TOK-03 使用 `"第一句话。"*2_000_000`（无数字），既不会触发 spans 扫描，也只测 `estimate_tokens`，无法暴露上述问题。
- 修复：
  1. 删除“每窗口遍历全部 spans”；改为对**切点邻域**做有界检测（例如 `text[max(0,end-64):end+64]` 内匹配数字 token），或对 spans 合并后按 `bisect`/双指针一次推进，并在方案中删除“可选”字样、给出复杂度证明与最坏情况。
  2. 句读回退改用 C 层扫描（`re.finditer` 一次收集边界位置，或 `rfind` 组合），避免 10.9MB 的逐字符 Python 循环。
  3. PERF-01 必须用真实 10.9MB 语料（含 77K 保护区间）而非无数字合成串；把实测值写进方案。若优化后仍达不到 2s，应改阈值并附实测数据，而不是保留不可达门。
  4. 补充 T-WIN 性能用例：10.9MB 真实文本 + 数字密度高文本，断言全量 chunk 时间与最大单块长度。

### P0-2 PDF 结构门失败：跨块标题栈被重置

- 位置：方案 §4.8 `_text_drafts`/`chunk` 伪代码（每 block 独立 `split_sections`，L684-711）、§4.9 PDF 行（L780：“不改解析；块级标题识别交给 headings.split_sections”）、§9 结构门 L1086
- 问题：PDF 解析器每页一个 block，`seed = block.get("section_path") or ...` 对 PDF 恒为空；`split_sections` 在每个 block 内从零建立路径。上一页末尾的章节标题不会带入下一页，导致大量页首内容无 `section_path`。方案没有“跨 block 维护 running_path/clause”的设计。
- 证据（三一重工2025年年度报告.pdf，250 页）：
  - 按方案“每 block 独立扫描”：700 个 draft，338 个带路径，覆盖率 **48.3%**，低于 60% 门槛。
  - 在 chunker 内跨 block 携带上一 span 的路径（`seed_path=last_path`）：698/700，覆盖率 **99.7%**。
- 另外，T-INT-03 允许“无 fixture 则用文本模拟”，会让 48.3% 的真实缺陷在模拟文本上“通过”；这与 §1.3 L64“禁止真实 PDF 解析”又互相冲突（见 P1-8）。
- 修复：
  1. 在 `FixedWindowChunker.chunk` 内维护文档级 `running_path` 与 `running_clause`，每处理完一个 block/span 后更新，并作为下一个 block 的 `seed_path`；仅在同一 document 内生效，换文档重置。
  2. PDF 页首若处于上一页章节中，chunk 仍写入继承的 `section_path`；页内新标题按层级截断。
  3. 结构门必须用真实 PDF（或离线抽取后提交的文本 fixture）验证，禁止用“模拟文本”替代；测试输出覆盖率与 mode（per-block/carry）以便审计。
  4. 增加回归用例：两页文本、第一页末有“第三章 业务规则”、第二页无标题，第二页 chunk 的 `section_path` 必须为 `["第三章 业务规则"]`。

### P0-3 TOC 与条款识别在真实语料上失效

- 位置：方案 §4.4 `_TOC_RE`（L330）、`detect_heading`（L344-380，长度/句号拒绝在 clause 判断之前）；§4.9 DOCX 加粗兜底；§8.2 T-HEAD-03（仅点线 TOC）
- 问题：
  1. `_TOC_RE` 只匹配 `.`/`…`/`·` 引导符，**不匹配制表符或连续空格 + 页码**；真实 DOCX 的 TOC 段落形如 `第一章 总则\t6`，会被识别为标题并压入标题栈。
  2. `detect_heading` 先执行 `len(s) > MAX_HEADING_CHARS` 与 `"。" in s` 拒绝，再执行 clause 判断；真实法规常见“第十二条 公司应当……。”整段作为一段，长度 64 时直接返回 None，clause 永远识别不到。
  3. DOCX 解析器的“全 run 加粗 + 短行”兜底会把 `目   录`、TOC 条目当作标题，进一步污染路径。
- 证据（`上海证券交易所交易规则（征求意见稿）.docx`，483 个非空段落）：
  - `detect_heading` 识别出 **60** 个“标题”，其中 **30** 个来自 `toc 1`/`toc 2` 样式；30/30 个 TOC 段落全部被误判；例如 `'第一章 总则\t6'` 返回 `('heading', '第一章 总则 6', 2, False)`。
  - 该文档的条款行识别数为 **0**；`'第十二条 公司应当依法合规经营。……'`（64 字）返回 None。
  - 用点线 `第一章 总则......12` 的 T-HEAD-03 能通过，但真实语料的制表符 TOC 不通过。
- 修复：
  1. `_TOC_RE` 增加 `\t`、`\s{2,}` 后的页码形式：`(?:\.{3,}|…{2,}|·{3,}|\t|\s{2,})\s*\d+\s*$`；并在 DOCX 解析器显式跳过 `toc*` 样式与“目 录/目录”行，识别 TOC 区域直到首个正文标题。
  2. 把 `_CLAUSE_RE.match(s)` 提到长度/句号拒绝之前；命中即产生 clause 边界（只把前缀“第X条”作为 clause，不要求整段 ≤60 字），长条款段落仍按窗口切分但携带 clause。
  3. 增加真实语料用例：制表符 TOC、长条款段落、`目 录` 行；T-HEAD-03 不应只用点线 fixture。
  4. 结构覆盖率的统计需区分“路径非空”与“路径正确”，否则 30 个假标题也能让 DOCX 覆盖率“达标”。

### P0-4 表格行组的 `char_start/char_end` 与 `chunk.text` 不一致，anchor 无法定位原文

- 位置：方案 §3.2 L171-172（“块内字符起点/终点”）、§4.6 规则 6/9（L590：“`char_start/char_end` 取该组首/末数据行在原文中的偏移（不含重复表头）”）、§4.8 L750-762（anchor 写入 `d.char_start/char_end`）
- 问题：
  - 行组 `chunk.text` 按规则 6 输出 `title\nheader\nunit\ndata...`，包含**重复表头/单位/标题**；而 `char_start/char_end` 只覆盖首/末数据行，不含这些重复行。
  - 因此 `chunk.text` 不是 `source[char_start:char_end]`，甚至不是原文的连续子串；消费方（高亮、定位、审计）无法用 anchor 还原 chunk。
  - §3.2 把字段定义为“块内起点/终点”，规则 9 又把语义改成“首/末数据行偏移”，两处定义冲突。
- 证据（82K CSV，`body` 为 `table_text` 结果，82,542 字符、800 数据行）：
  - 第 1 组：`len(chunk.text)=4,075`，按规则 9 的 span 长度仅 **3,988**；`body[span]` 从数据行开始，丢掉了表头。
  - 第 2 组（表头 + 第 41-80 行）：`chunk.text in body == False`；`body.index(header)=0`，而第 41 行偏移为 **4,076**，声明 span 的起点远在表头之后。
  - 单元测试 `test_protocols.py::test_chunker_keeps_table_whole` 只断言单块 `chunk.text == table`（880 字符），覆盖不到行组场景。
- 修复（二选一，推荐 A）：
  - A. 明确 anchor 为“数据行 span”：改名/新增 `data_char_start`、`data_char_end`，并增加 `header_char_start`、`header_char_end`、`title_char_start` 等源位置；在契约中写明 `chunk.text` 对行组是合成文本、非连续切片，禁止用单一 `[char_start,char_end)` 还原。
  - B. 保持 `char_start/char_end` 为连续源切片，但行组 `chunk.text` 不重复表头（表头只进 anchor），同时接受检索上下文的损失。
  - 无论哪种，合并片段插入 `\n` 也会破坏连续偏移（§5.6 L936），需在 anchor 增加 `char_exact: bool` 或在合并时记录片段跨度列表；T-CHK-05 目前只断言字段存在，应增加“span 切片可复现文本”的断言（合成文本除外）。

### P0-5 前缀回滚声明与实现矛盾：关闭配置后旧 chunk 仍走前缀

- 位置：方案 §4.7 `index_text`/`prompt_suffix`（L625、L645：“均检查 `chunk.anchor.get("context_version") == 1`”）、§4.8 `_to_chunk` L763（“if p.context_prefix_enable: anchor['context_version']=1”）、§6 配置回滚（L~967：“`CONTEXT_PREFIX_ENABLE=false` 关闭前缀（embedding/BM25/prompt 全部退回原文）”）、§7.4 L1001-1004
- 问题：
  - 前缀是否启用只由 **chunk 落库时的 anchor** 决定；`index_text(chunk)`/`prompt_suffix(chunk)` 是纯函数，没有运行期配置入参。
  - 已入库 chunk 的 anchor 已有 `context_version=1`，即使把 `FINRAG_CHUNK_CONTEXT_PREFIX_ENABLE=false` 并重启，`_load()` 仍会为 BM25 加前缀，`upsert` 重新嵌入仍加前缀，`prompt_suffix` 仍追加来源行；已持久化的向量更是无法自动“退回原文”。
  - 方案声称“embedding/BM25/prompt 全部退回原文”，但测试 T-CTX-05 只覆盖“旧 anchor 无 context_version”，没有覆盖“anchor=1 + 配置关闭”。
- 修复：
  1. 把 `prefix_enabled: bool` 作为运行期参数传入 `index_text`/`prompt_suffix`（由 Container/Settings 注入 `HybridIndex` 与 `prompts`），或增加启动时内存视图：配置关闭时忽略 anchor 的 `context_version`。
  2. 明确向量回滚语义：若要求“关闭后 embedding 也回原文”，必须重建向量（或同时保存原文向量）；若接受“仅影响新接入”，就在 §6/§7.4 改写回滚说明，禁止写“全部退回原文”。
  3. 新增 `T-CTX-06`：anchor 含 `context_version=1` 且配置关闭时，`index_text == chunk.text`、`prompt_suffix == ""`；再新增一条 `_load()` 后 BM25 文本不含前缀的测试。

## 3. P1（高优先，影响正确性/可测性，但不单独阻断全部验收）

### P1-1 `effective_chars` 的 floor=64 会突破 `max_tokens` 硬预算

- 位置：方案 §4.3 L289-295（`floor=64`）、§4.2 校验 L249-253（`chunk_max_tokens >= 64`）
- 证据：`max_tokens=100`、前缀预留 100、`chars_per_token=1.0`、`safety=0.85` 时，`budget = min(85, 0) = 0 → max(64, 0) = 64`；正文 64 字符 + 前缀最多 100 字符 = 164，超过 `max_tokens=100`。当前校验允许 64..163 的配置。
- 修复：有前缀预留时 `floor=0`，或校验 `max_tokens * chars_per_token >= 164`；增加 T-TOK-04 边界用例。无前缀时保留 floor 需证明不超过预算。

### P1-2 warning 生成后没有落点

- 位置：方案 §4.5 `Piece.warning`（L457-460）、§4.6 `TablePiece.warnings`（L557-560）、§5.3 L908（“`anchor.audit_warnings` 可选；本期最低要求为日志 warning”）、§1.1 目标 4（“必须带 warning”）、T-WIN-05/T-TAB-05
- 问题：`_Draft`（L661-673）没有 warnings 字段，`_to_chunk`（L745-764）也不写 anchor；chunk 结构没有 warnings。`split_windows`/`split_table` 返回的 warning 在 chunker 层被丢弃，“必须带 warning”不可验收。
- 修复：在 anchor 增加 `warnings: list[str]`（仅错误码、去重、最多 3 个），或明确把目标 4 降级为“函数级返回 warning、日志记录”，并同步修改测试断言。

### P1-3 表格前缀 60 字 vs `table_header` 200 / `table_unit` 120 上限冲突

- 位置：方案 §3.2 L168-169（header ≤200、unit ≤120）、§4.7 前缀组装（title≤40、section≤40、clause≤20、表格描述≤60、总长≤100）、T-CTX-02
- 问题：长表头（例如 86 字符仅算短表头，200 字符上限更常见）无法在 60 字符的表格描述内“含表头/单位/行区间”；T-CTX-02 若断言完整表头会失败，若只断言片段则测试意义不足。
- 修复：明确前缀只取表头前 N 字 + `…`，并给 T-CTX-02 一个长表头 fixture 与精确断言；或提高 `PREFIX_MAX_CHARS` 到 160 并同步 token 预留；表格 chunk 预算与 `index_text` 总预算需重新计算。

### P1-4 基线数字错误：193 vs 实际 202

- 位置：方案 L4、L48、L1084、L1152
- 证据：`pytest tests --collect-only -q` → `202 tests collected in 3.83s`；此前全量运行 `202 passed, 1 warning in 369.18s`。
- 修复：验收门与 Step 10 改为“202 + 新增测试全过”，并注明收集命令；否则 Agent5 无法判断基线。

### P1-5 `_Draft.section` 对正文草稿未定义，`test_protocols.py:69` 有回归风险

- 位置：方案 §4.8 `_Draft`（L661-673）、`_text_drafts`（L700-711）、`_to_chunk` L764（`chunk.section = d.section`）
- 证据：`tests/test_protocols.py:61` 的 block 为 `section="一"`，L69 断言 `chunks[0].section == "一"`；方案没有说明正文草稿的 `d.section` 取 `block["section"]`、`span.section_path[-1]` 还是 `None`。
- 修复：明确 `d.section = span.section_path[-1] if span.section_path else block.get("section")`（最深标题优先，否则沿用块 section）；表格块沿用块 section 或 sheet；补一条显式测试。

### P1-6 `keep_table_whole=False` 的回退不是“旧窗口行为”

- 位置：方案 §4.8 L714-715（注释“应急回退：旧窗口行为”，实际 `size=table_budget`、`overlap=0`）
- 问题：旧行为是 `size=p.size=800`、`overlap=p.overlap=120`；新回退是 1275 字符、无重叠、且 anchor 不写表头字段。关闭开关的语义与注释不符，外部用户按旧语义回退会得到不同切片。
- 修复：回退分支使用 `p.size`/`p.overlap`，或把开关改名为 `table_row_group_enable` 并在文档中明确“False = 无重叠大窗口”，同时补回归测试。

### P1-7 数值多重集验收的归一化规则不完整

- 位置：方案 §9 语料门 L1085（“数值多重集一致（扣除重复表头/单位）”）、§5.9、T-INT-01
- 证据：82K CSV 表头含 `涨跌1`、`涨跌2`；按“输出扣除重复表头、源不扣”比较，实测缺失 **2** 个数字（1 和 2）。若按字面实现，P0-6 会对合法输入误报缺失；若从输出扣表头但源不扣，又会把表头数字当成“要求存在”的数据。
- 修复：定义统一归一化：源与输出都先去掉 title/header/unit 行，再做数字多重集；单元格拆分产生的重复 label 单独计入“重复”而非“缺失”；测试用同一函数处理两侧。

### P1-8 “测试禁止真实 PDF”与语料/结构门互相矛盾

- 位置：方案 §1.3 L64（“禁止真实网络与真实 PDF 解析”）、§8.1 `test_chunking_corpus.py`、§8.2 T-INT-03（“无 fixture 则用文本模拟”）、§9 结构门 L1086
- 问题：结构门要求真实年报 PDF ≥60%，但测试约束禁止真实 PDF 解析；T-INT-03 又允许文本模拟，正好掩盖 P0-2 的 48.3% 真实缺陷。三者不能同时成立。
- 修复：把测试分为“离线单元/集成（假 loader）”与“语料门（opt-in，允许真实 PDF，仅手动/Agent5 执行）”；结构门必须跑真实 PDF 或提交抽取后的文本 fixture，并在结果中标记数据来源；`skip` 不得记为通过。

### P1-9 单元格拆分后的 `row_start/row_end` 与“连续不重不漏”冲突

- 位置：方案 §4.6 规则 7/9（L584-590）、T-TAB-05
- 问题：一行 4KB 被拆成多个子行时，每个子块都对应同一原始数据行；若都写 `row_start=row_end=该行`，就重复；若写递增子行号，就不是“原始数据行”。规则 9 的“连续且不重不漏”无法成立。
- 修复：为单元格拆分定义 `row_start/row_end` 允许重复并增加 `cell_part` 序号 + `cell_split` warning，或把行区间改为半开区间并允许多块共享同一行；同步属性测试。

### P1-10 “首行均为表头”与“标题重复”输出顺序冲突

- 位置：方案 §1.1 目标 1（L44）、§4.6 规则 6（`title\nheader\nunit\ndata...`）、T-TAB-04（标题重复）、drawio 表格框“首行表头”
- 问题：有标题行时 chunk 首行是标题，不是表头；按目标 1 或图中描述写断言会失败。
- 修复：改为“每块首部包含表头（标题行可选前置）”，或在规则中固定 header 永远第一行、title 放 header 之后（同时改前缀/重复逻辑）。

### P1-11 anchor p95 ≤900B 未被 caps 保证

- 位置：方案 §3.2、§3.4、§9 契约门 L1088
- 证据：典型锚实测 561-598B（82K CSV 表格 598B、DOCX 正文 561B）；但 caps 允许 `table_header` 200 字符 + `table_unit` 120 + 4×40 section + clause 40，中文 UTF-8 下可超过 1.5KB，`source_uri`/`title` 还未截断。p95 只是估算，没有生成式断言。
- 修复：增加“按语料生成全部 anchor 并统计 p95”的测试；对 `title`/`source_uri` 设上限或只存稳定短标识；若确需 200 字符表头，应提高契约门阈值并说明。

## 4. P2（建议修正，不阻断一期）

1. `estimate_tokens` 的“保守上界”只对默认中文/英文 tokenizer 近似成立；BGE/Qwen 等对罕见 CJK 可能 >1 token/字符。建议增加“按部署模型抽查最长 20 条”的脚本，而不是仅凭公式。
2. `_merge_fragments` 插入 `"\n"`（L737）后 `char_end` 继续沿用末片段，合并文本长度与跨度不一致；与 P0-4 一起定义 `char_exact`/片段跨度。
3. 表格快速路径忽略 `table_max_rows`（规则 5 已说明是 880 测试兼容例外），但 `table_max_rows` 因此不是硬上限；文档需明确“仅切分时生效”。
4. 表头/单位/标题启发式脆弱：前 5 行、标题 ≤30、单位行正则；多行表头、表头前有说明文字、单位在表内都会误判。建议无把握时返回 warning 并回退窗口。
5. `cells = row.split(" | ")` 对单元格内含 `" | "` 的 CSV/HTML 表格会错列；`table_text` 应转义或使用不可冲突占位符，并在 `plan_table` 中还原。
6. 表头超 60% 预算时“各单元格截 12 字符”会导致同一表不同行组表头不一致；建议整表统一截断并写 warning。
7. DOCX 表格当前统一追加到文档末尾（`docx.py:42-45`），继承最后一个 section；表格的 `section_path` 可能错位。方案 §4.9 未处理表格在正文中的顺序。
8. drawio 的 anchor 框只写了 `strategy_version/section_path/clause/table_header/unit/row_start-end/sheet/block_index`，缺 `char_start/char_end`、`page_start`、`block_kind`、`context_version`；图例写“灰虚线 = 阶段 2 或回滚开关”，但图中没有 `STRUCTURE_ENABLE`/`CONTEXT_PREFIX_ENABLE` 回滚节点。建议补框或改图例。
9. 方案 §8.3 一处 `ruff check src`、Step 10 一处 `ruff check src tests`；建议统一为 `src tests` 并说明新增测试也需 lint。
10. 语料门写“100 份 mock 接入 100%”，但 `test_chunking_corpus.py` 指向真实 `FINRAG_CORPUS_DIR`；mock 接入无法验证结构覆盖/数字完整性，建议拆成“mock 接入 smoke”与“真实语料结构门”两项。
11. `prompt_suffix` 把 title/section 原文拼进提示词，若其中含 `[n]` 或定界符片段，可能干扰引用格式；建议对来源行做轻量转义（去除 `[数字]` 形态）或固定模板。
12. `structure_enable=False` 只影响新接入的切片；存量 chunk 仍带 `section_path` 且前缀照常使用。若这是回滚语义，应在 §7.4 写清楚“仅新接入生效”。

## 5. 验收门核验表

| 门 | 方案声明 | 实测/核验 | 结论 |
|---|---|---|---|
| 回归门 | 193 + 新增测试全过；`ruff check src` 0 | 收集 202 项；全量 202 passed, 1 warning, 369.18s；ruff 0.17.3 通过 | **声明数字错误，其余通过** |
| 性能门 | 10.9MB TXT ≤2s；82K CSV ≤0.3s；O(n) | 10.9MB 无数字合成 3.6s；Apple 10.9MB（77,716 spans）5% 1.08s、10% 5.28s、20% 19.56s，全量外推 97.8s/489.1s；82K CSV 切分 <0.1s | **失败（P0-1）** |
| 语料门 | 82K CSV 每块 ≤1275、表头重复、数值多重集一致 | 82,542 字符、800 数据行、73 块、最大 1,274，均 ≤1,275；表头重复正确；数值多重集按“仅输出扣表头”比较缺 2（表头 `涨跌1/2`），归一化未定义 | 字符/表头通过；**数值规则需修（P1-7）** |
| 结构门 | DOCX ≥80%、PDF ≥60%、HTML ≥80% | DOCX：60 个标题中 30 个 TOC，clause=0；PDF：700 drafts 中 338 带路径=48.3%；跨块携带=99.7% | **PDF 失败（P0-2）；DOCX 假阳性（P0-3）** |
| 契约门 | strategy_version=2；anchor p95 ≤900B；无新列 | 典型 anchor 561-598B；caps 允许 >1.5KB；anchor 只进 JSON，无新列设计正确 | 字段/无新列通过；**p95 未证（P1-11），char offsets 不成立（P0-4）** |
| 提示词门 | `[n] 原文` 连续；snippet 无前缀；旧 chunk 无来源行 | `prompts.py:36-37` 保持 `[n] 原文`；`test_generation.py:97`、`test_pipeline.py:92` 断言可满足；旧 chunk 由 `context_version` 判断 | 设计通过；**回滚场景未覆盖（P0-5）** |
| 880 表格兼容 | 1 块且 text 完全相等 | 表格长度 880 ≤ 1275；快速路径原样返回 | 通过 |
| 引用/测试文件 | 方案引用 `test_ingest_async.py` | 文件存在，407 行，14,770 B；`test_generation.py:97`、`test_pipeline.py:92` 均存在 | 通过；用户“文件不存在”的前提不成立 |
| 架构图 | drawio/PNG 与方案一致、可读 | PNG 6603×4084 RGBA，原生裁切可读；主干与三分支、阶段 2 虚线清晰 | 基本通过，3 处小修（见 §6） |

## 6. 架构图结论

**可读性：PASS。** `docs/架构图-切片改造方案.png` 为 6603×4084 RGBA，原生分辨率下上传→Parser→blocks→headings→表格/结构/窗口三分支→anchor→context→Embedding/BM25/Prompt 的主干可读，箭头与文字无重叠到不可读的程度；阶段 2 的 P0-5/P0-6 虚线区域可辨识。

**一致性：基本通过，建议小修（P2，不阻断）：**

1. anchor 框省略了 `char_start/char_end`、`page_start`、`block_kind`、`context_version`，与 §3.2 契约表不一致；至少补一行“char_start/end · page_start · block_kind · context_version”。
2. 表格框写“首行表头”，而方案规则 2 是“前 5 行中第一个含 `" | "` 的行”；且目标 1 写“每块首行均为表头”，与“标题行重复”冲突，图中应统一为“首部含表头（标题可选前置）”。
3. 图例写“灰虚线 = 阶段 2 或回滚开关”，但图中没有 `STRUCTURE_ENABLE`、`CONTEXT_PREFIX_ENABLE`、`KEEP_TABLE_WHOLE` 回滚节点；要么补两个虚线开关框，要么把图例改为仅“阶段 2”。
4. 阶段 2 的虚线连接目前悬空，建议锚到具体模块（P0-5→prompts/pipeline，P0-6→ingest_service 删除前）以避免读者误解执行顺序。

## 7. Agent3 实施风险清单（按 Step）

| Step | 风险 | 必须动作 |
|---|---|---|
| 1 策略/配置 | floor=64 允许预算超额；基线 193 写死 | 先修 `effective_chars` 边界与校验；把验收基线改为 202 |
| 2 token 估算 | 只测无数字长文本，掩盖 spans 问题 | 增加含日期/金额/千分位的 10.9MB 计时；确认不引入全量正则 |
| 3 窗口/数字守卫 | 伪代码 O(windows×spans) 会直接卡死；warning 丢失 | 改为切点邻域/合并 spans+游标；定义 warning 落点；补 T-WIN-05 的可见断言 |
| 4 结构识别 | 制表符 TOC、长条款、`目 录` 误判 | 实现 TOC 区域/样式跳过；clause 前置判断；真实 DOCX fixture |
| 5 表格行组 | char offsets 与重复表头冲突；单元格拆分行号重复 | 先定 anchor 契约（P0-4）；补 82K 行组 span 断言；统一数值归一化 |
| 6 前缀 | 回滚只在落库时生效；header/unit 超 60 字 | 加运行期开关；定义表头截断；长表头 T-CTX-02 |
| 7 Chunker 编排 | `_Draft.section` 未定义；合并破坏偏移；keep_table_whole 回退不符 | 明确 section 取值；合并记录片段跨度；回退用旧 size/overlap |
| 8 索引/提示词 | 旧 chunk 关闭前缀仍加来源行；向量已带前缀 | 运行期参数传入 `index_text`/`prompt_suffix`/`HybridIndex`；决定是否重建向量 |
| 9 解析器 | DOCX 加粗兜底把 TOC 当标题；表格顺序/继承 section | 排除 toc 样式；表格按文档顺序；HTML h1-h6 有测试 |
| 10 全量回归 | 仍按 193 验收；PERF 用合成串 | 以 202 为基线；PERF 用真实语料；`ruff check src tests` |
| 11 P0-6 校验 | 数值多重集归一化错误会误拒收 | 源/输出统一去表头/单位/标题；单元格重复 label 单列 |
| 12 P0-5 预算 | 与切片前缀预算叠加，可能重复扣减 | 明确 context 预算口径，至少 1 条、引用编号对齐 |

## 8. 给 Agent2 的方案修订点（按优先级）

1. **重写 §4.5 性能设计**：删除“每窗口全量 spans”和“游标可选”，改成切点邻域检测或合并区间 + `bisect`；把 PERF-01 改为真实 10.9MB（含 77K 保护区间），并写明实测值与阈值来源；同时优化句读扫描，消除 3.6s 的无数字基线。
2. **在 §4.8 增加跨 block 的 `running_path`/`running_clause`**：PDF 页间继承；把结构门改为真实 PDF/fixture，禁止文本模拟替代；补充两页继承用例。
3. **加强 §4.4 的 TOC/条款识别**：制表符/空格页码、`toc*` 样式、`目 录` 区域；`_CLAUSE_RE` 提前到长度/句号拒绝之前；用真实法规 DOCX 做 T-HEAD fixture，并区分“路径非空”与“路径正确”。
4. **修正 anchor 契约**：明确 `char_start/char_end` 是数据行 span 还是连续切片；行组文本含重复表头时不得声称 `chunk.text = source[span]`；给出 `data_char_*`/`header_char_*` 或 `char_exact` 方案，并让 T-CHK-05 验证可复现性。
5. **让前缀回滚真实生效**：运行期 `prefix_enabled` 贯穿 `index_text`、`prompt_suffix`、`HybridIndex`；明确已持久化向量的回滚需要重建或另行存储；新增 T-CTX-06。
6. **修正预算边界**：`effective_chars` 的 floor 与 `max_tokens` 约束二选一；给 `max_tokens<164` 明确校验或禁用前缀。
7. **补齐 warning 落点**：anchor 增加错误码列表或明确降级为日志/函数返回；同步目标 4 与 T-WIN-05/T-TAB-05。
8. **统一验收与文档**：基线 202；`ruff check src tests`；语料门拆 mock smoke/真实结构门；数值多重集归一化定义；修正“首行均为表头”“193”等文字。
9. **表格契约细节**：单元格拆分的 row 区间/`cell_part`、`" | "` 转义、表头统一截断、`keep_table_whole=False` 回退语义、表头/标题顺序；补属性测试。
10. **drawio 小修**：补 anchor 字段、回滚开关节点、表头措辞与阶段 2 连线锚点；PNG 重导出。

---

**终审意见**：方案方向与模块拆分可保留，但当前文本存在 5 个会导致验收失败或数据契约错误的 P0，必须先修订并由 Agent1 复审后再进入 Agent3 实施；P1 建议同批修订，避免 Agent3 在实现中自行猜测语义。
