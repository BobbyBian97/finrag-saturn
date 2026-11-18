# 核心切片算法独立复核报告

- 日期：2026-11-17
- 角色：独立复核（仅核心算法侧；集成/E2E 由另一报告覆盖）
- 范围：`core/ingest/{tokens,windows,headings,tables,context,chunkers}.py`、`types.py`（ChunkPolicy/Chunk/Document）、`config.py` 的 `FINRAG_CHUNK_*` 校验、`tests/test_chunk_*.py`
- 对照：`reports/chunking-agent2-plan.md` §3.2、§4.2–4.8、§5、§8；`reports/chunking-agent5-acceptance.md`
- 方式：源码逐行核对 + 定向 pytest + 本机对抗脚本 + 真实语料抽查；只读，未改 src/tests/config，未提交
- 结论：**条件通过，不建议按 A5“8 门全过”定稿**。主路径质量可用，但边界契约尚未闭环
- 分级统计：**BLOCKER 0、MAJOR 5、MINOR 8、NOTE 5**

## 1. 复核基线

| 项目 | 实测 | 说明 |
|---|---|---|
| 定向回归 | `pytest tests/test_chunk_{windows,tokens,headings,tables,context,structure}.py -q` → **61 passed, 1 skipped in 2.46s** | skip 为性能门 opt-in |
| 性能门 opt-in | `FINRAG_PERF_TESTS=1 pytest tests/test_chunk_tokens.py -q` → **6 passed in 1.29s** | 与 A5 一致 |
| Ruff（核心改动文件） | `ruff check src/finrag_saturn/core/ingest src/finrag_saturn/config.py src/finrag_saturn/types.py` → **All checks passed** | 抽查通过 |
| 真实语料 | `D:/workspace/AI-RAGFinance/docs/测试资料`；Apple 10-K 10,902,198 字符 | 与 repo 同级、不入 git |
| 验收脚本 | 仓库内**不存在** A5 的指标脚本 | A5 精确数字无法原样复算 |
| 历史库 | `data/finrag.db` 仅 1,946 条旧 anchor（无 `strategy_version`） | 无法用旧库复核 A5 的 1,103 chunks |

复现探针（临时、未入库）：`D:\Users\Bobby\Documents\chunk_core_probe.py`、`chunk_core_probe2.py`、`chunk_corpus_probe.py`。

## 2. A5 验收指标独立复核

| A5 声称 | 本次独立实测 | 判定 |
|---|---|---|
| 全量 300 passed / 3 skipped、ruff 0 | 未重跑全量（避免与并行 agent 抢 CPU）；6 个 chunk 测试文件 61 passed/1 skipped，性能门 6 passed，ruff 0 | 子集一致，全量未独立复现 |
| 82K CSV → 75 chunks、max 1098、表头 75/75、数值 missing=0 | 中金所 20261111：83,062 字符 / 801 行 → 73 chunks、max **1273**、表头 **73/73**、数值 11,569 个 **missing=0 / extra=0**、char_exact 违规 0、anchor max 612B；全部 8 个 CSV：286 chunks，anchor p50 612 / p95 632 / max 632B | 方向与量级一致；A5 精确文件未入库，无法逐字复现 |
| 10.9MB `split_windows` 0.717s、数字 token 0 切断 | Apple 10-K：`estimate_tokens`=3,755,416（0.118s）；size800/overlap120 → **17,197 片、0.817s、max 800、0 warning**；`_PROTECTED_RE` 命中 **77,716** 个 | 复现（耗时受机器负载影响）；但只说明 ASCII 数字场景 |
| 契约门：1,103 chunks 全部 v2；anchor p95=631B/max=928B；warnings≤3；char_exact 1,073 条 0 违规；11 列 | 8 个真实 CSV 286 anchors p95=632B/max=632B，与 p95 吻合；`PRAGMA table_info(chunks)` 仍 11 列；真实 CSV char_exact 0 违规。1,103 条样本/脚本不存在，无法复算 | 部分可复现；“单条≤2048B”被合成反例证伪（M-01） |
| M1–M8 修复与回归测试 | 对应测试全部通过；表头/单位重复、预算、seed 层级、warning 优先级等探针未发现回退 | 在已覆盖范围内确认 |
| 结构/异步/提示词门 | 不在本报告范围 | 未评估 |

结论：A5 的核心数据**不是编造的**，常规语料上的吞吐、数值完整性、表头重复、anchor 量级都可独立复现；但“8 门全过、100% 契约”属于**过度概括**，A5 未覆盖本报告的边界反例。

## 3. 缺陷清单

### 3.1 BLOCKER（0）

无。

### 3.2 MAJOR（5）

**M-01 [MAJOR] `_finalize_anchor` 追加 `anchor_truncated` 后可重新突破 2048B**

- 位置：`src/finrag_saturn/core/ingest/chunkers.py:321-359`（循环 324-347，warning 追加 348-358）
- 证据：构造各字段达上限的真实表格块（title=80 汉字、source_uri=300 汉字、section_path 4×40、clause/sheet=40、table_header 200），经 `FixedWindowChunker` 产出的 anchor：
  - pad=76：**2079B**，`warnings=['anchor_truncated']`
  - pad=56：**2049B**
  - 循环本身能截到 ≤2048；越界发生在退出循环之后追加 `anchor_truncated`，且未再次测长
- 影响：违反 plan §3.2 第 267 行“UTF-8 JSON 序列化 >2048B 时截断”的硬上限，也直接推翻 A5 契约门“单条≤2048B”；下游若按契约分配定长字段/做校验会失败
- 修复方向：把 `warnings` 纳入同一预算循环；先预留 3 条 warning 的最坏字节，或在追加 `anchor_truncated` 后重新执行测长/截断，直到真正 ≤2048；避免原地修改入参，便于测试。补“临界 2048B”回归

**M-02 [MAJOR] 跨 block 合并后 anchor 的 block_index/char span/fragment_spans 不可解析**

- 位置：`chunkers.py:261-270`（合并条件缺 block_index）、`276-286`（char_end 取下一块偏移）、`409-412`（只写 fragment_spans，无每片 block 下标）、`370-375`（只写首块 block_index）
- 证据：两个 block（`"第一条 短句一。"`、`"短句二。"`，同 page/路径/clause，min_chunk_chars=50）合并为一个 chunk：
  - `text='第一条 短句一。\n短句二。'`
  - `block_index=0`、`char_span=(0,4)`、`char_exact=False`
  - `fragment_spans=[[0,8],[0,4]]`
  - 第二片 `[0,4]` 是相对 block 1 的偏移，但 anchor 没有记录 block 1；`char_end=4` 指向 block 0 的 offset 4（“短句一。”之前），不能代表合并文本末尾
- 影响：plan §3.2 第 265 行要求 `char_start=首片.start、char_end=末片.end`，该语义只有在同一 block 内成立；跨 block 时 block_index + char span 指向错误位置，fragment_spans 也无法还原，引用高亮/定位会错。`char_exact=False` 只能防“回放”，不能修复定位元数据
- 修复方向：最小修复是在合并条件增加 `draft.block_index == merged[-1].block_index`，禁止跨 block 合并；若确需跨块合并，则扩展契约（如 `fragment_blocks` 或每片 `[block_index,start,end]`）并同步下游。补跨块 anchor 字段断言

**M-03 [MAJOR] 全角数字日期/金额被静默切断（预过滤与正则均只覆盖 ASCII 分隔符）**

- 位置：`windows.py:15-25`（`_PROTECTED_RE`）、`27-34`（`_TOKEN_CHARS`/`_BROAD_RE` 仅 ASCII 数字与符号）、`57`（早退）、`60-82`（邻域扩张）
- 证据：
  - `date="２０２４年１２月３１日"; text=(date+"，营业收入为１２．５亿元。")*12; split_windows(text, size=100, overlap=20)` → 4 片、**0 warning**，片 `[0,96)` 结束在日期 token `[76,168)` 内部
  - `_PROTECTED_RE.fullmatch("２０２４年１２月３１日")` 为真，但 `_TOKEN_CHARS` 不含全角数字，边界两侧均为全角数字时第 57 行直接返回“无 token”
  - 即使修预过滤，正则也覆盖不全：`１２．５亿元` 只命中 `５亿元`，`２０２４．１２．３１` 无命中（全角点/逗号/斜杠不在模式内）
- 影响：§5.3/§5.3-(1139) 要求“任何 ≤窗口长度的 token 不被切断”；PDF/Word 转换文本中的全角日期、金额可被静默切开且无 warning，违反数值完整性；A5 的数值门只验证了 ASCII 数字，无法发现
- 修复方向：对检测视图做 NFKC 归一化并保持源偏移映射，或同时把全角数字 `０-９`、`．，／－％＄￥` 加入 `_TOKEN_CHARS`/`_BROAD_RE`/`_PROTECTED_RE`；补全角日期、全角小数金额、全角千分位的随机测试

**M-04 [MAJOR] 多行表头未触发 `table_plan_uncertain`，第二行表头被当作数据**

- 位置：`tables.py:95-101`（前 5 个非空行中第一个含 `" | "` 的即表头）、`149-156`（其后的非空行全部作为数据）；`chunkers.py:201-210` 只在计划已带 `table_plan_uncertain` 时回退
- 证据：
  ```text
  header='科目 | 金额 | 占比'
  rows=['项目 | 2024年 | 2023年', '营业收入 | 12.5 | 10.0', '营业成本 | 8.0 | 7.0']
  plan.warnings=()
  ```
  分片后“项目 | 2024年 | 2023年”作为第一行数据重复/计数，row_start/row_end 整体偏移
- 影响：直接违反 plan §4.6 规则 12（plan 第 746 行）——“多行表头、单位在表内等启发式无把握时必须返回 `table_plan_uncertain` 并回退窗口”；A5 的 `missing=0/extra=0` 只比较数字多重集，源表头数字与输出中的“数据行”数字两边都存在，因此**测不出表头被当数据**；还会造成行号引用错误、检索把年份列名当财务数据
- 修复方向：在 `plan_table` 检测表头续行（相邻行 pipe 数相同、单元格以非数值/年份/单位为主，或后续行才开始出现数值），命中则加 `table_plan_uncertain` 并回退；同时检测表内单位行。补双行表头、三行表头、表内单位用例

**M-05 [MAJOR] `split_sections` 存在隐藏 O(H·n) 二次复杂度**

- 位置：`headings.py:183`：每个非条款标题都执行 `at_block_start = not text[:offset].strip()`，按偏移复制整段前缀
- 证据（best-of-3，避免并行负载干扰）：
  | 输入 | 字符数 | 耗时 |
  |---|---|---|
  | 4,000 个“第N章 标题” | 62,889 | 0.234s |
  | 8,000 个 | 126,889 | 0.705s |
  | 16,000 个 | 260,889 | **3.140s** |
  | 8,000/16,000/32,000 条条款（对照） | 230,889/468,889/948,889 | 0.221/0.494/0.916s（线性） |
- 影响：标题密集的 DOCX/PDF（或构造上传）切片时间超线性增长；违反 plan §4.4 的 O(n) 声明，A5 性能门只测了无标题的 10.9MB 纯文本，未覆盖真实结构文本；10MB 级标题密集文档可造成分钟级阻塞
- 修复方向：用单次线性扫描维护 `seen_non_ws`（或每行更新 `at_block_start` 状态），替代每次切片前缀；补“标题密集文本”性能回归。条款路径已线性，可作为修复后对照

### 3.3 MINOR（8）

**m-01 [MINOR] TOC 条款行（单空格页码）在 TOC 判断前被识别为 clause**

- 位置：`headings.py:96-98`（clause 优先）早于 `113`（`is_toc_entry`）；`_TOC_ENTRY_RE` 在 `45`
- 证据：`detect_heading("第十二条 证券发行 12")` → `Heading(text='第十二条', level=0, is_clause=True)`；`split_sections("第十二条 12\n正文内容。")` 生成 `clause='第十二条'` 的 span；制表符版本返回 `None`（被 `_TOC_RE` 提前拦截）
- 影响：PDF/无样式 TOC 的单空格页码行会伪造条款边界与 anchor.clause；plan §4.4 要求 TOC 行不得进入标题状态
- 修复方向：把 `is_toc_entry()` 判断移到 clause 匹配之前，或仅当行尾页码模式成立时不产生 clause；补条款型 TOC 用例（空格/制表符/点线三变体）

**m-02 [MINOR] 无数据行表格写入 `row_start=0/row_end=0`，`data_char_*` 指向表头，前缀显示“行 0-0”**

- 位置：`tables.py:353-403`（快速路径），`387` 的 `row_start=1 if plan.rows else 0`，`355-359` 的 data 回退到 header
- 证据：表 `"科目 | 金额\n（单位：人民币元）"` → anchor `row_start=0,row_end=0,data_char_start=0,data_char_end=7`（7 为表头终点），`header_char_*=(0,7)`，`prefix='财报表格｜表头:科目 | 金额｜单位:人民币元｜行 0-0'`
- 影响：契约规定 row_start 是 1-based 数据行起点；0 行不是合法值，data_char 指向表头会误导行级引用；前缀“行 0-0”向用户展示不存在的数据行
- 修复方向：无 `plan.rows` 时省略 `row_start/row_end/data_char_*`（或写明确的空语义并在前缀省略行区间）；补仅有表头+单位的 anchor/前缀测试

**m-03 [MINOR] 良性数字序列触发大量伪 `protected_token_hard_cut`**

- 位置：`windows.py:60-82`（扩张 10 次后返回 `(None, True)`）、`123-131`（据此写 warning）
- 证据：`split_windows("12345 " * 3000, size=800, overlap=120)` → 23 片，其中 **22 片**带 `protected_token_hard_cut`，但全文 `_PROTECTED_RE` 命中 **0** 个
- 影响：警告污染 anchor（≤3 条上限可能挤掉真实告警）、审计/验收误判硬切率；数据本身未丢
- 修复方向：扩张耗尽时先对候选区间执行 `_PROTECTED_RE` 验证，只有确实存在无法容纳的受保护 token 才报硬切；补“空格分隔长数字串”回归

**m-04 [MINOR] 长度 702 < 窗口 800 的长小数仍被切在“.”处（带 warning）**

- 位置：`windows.py:14`（`_BOUNDARY_RE` 含 ASCII "."）、`116-131`（先句读回退再守卫，守卫因 token 起点 ≤ start 无法再后退）
- 证据：`("9"*700 + ".5，")*4`，size=800/overlap=120 → 片 `[0,701)` 以“.”结尾，片 `[701,703)` 为 `"5，"`；首片带 `protected_token_hard_cut`；token `[0,702)` 长度 702 < 800
- 影响：§5.3 的“≤窗口 token 不被切断”在该边界不成立；长小数/编号被拆成碎片，overlap>0 时还会重复；warning 使其可发现，但契约已违反
- 修复方向：句读回退选中 "." 时先做数字邻域判定，若在数值 token 内则不作为句界；或先运行 token 守卫再扫描句读；补长小数（跨窗口起点/终点）测试

**m-05 [MINOR] 前缀预留少算 `【】\n` 3 字符，最小配置可超 token 预算 3**

- 位置：`tokens.py:18`（`PREFIX_RESERVE_CHARS=100`）、`context.py:136-139`（`index_text` 增加 `【】\n`）、`config.py:196`（前缀开启最小 164 = 100 + 64）
- 证据：构造 prefix 恰好 100 字符（title 40 + section 40 + clause 18 + 2 个分隔符），`index_text` 的字符开销为 **103**（`【】\n`）；`max_tokens=164, chars_per_token=1.0, safety=0.85` 通过校验且 `window=64`，索引文本为 `100+3+64=167` 字符。按本项目 `estimate_tokens`，换行不计、两个全角括号各 1 token，仍为 **166 token**，超过 164 预算 2 token
- 影响：边界配置下仍可能突破硬预算，embedding 端存在截断风险；A5 的“前缀≤100”只检查前缀本体
- 修复方向：预留 102–103（或在 `effective_chars` 中扣除包装字符），同步 config 最小值/文档/测试；或把包装符计入前缀 fuzz

**m-06 [MINOR] 前缀为空时 anchor 仍写 `context_version=1`**

- 位置：`chunkers.py:413-414`（只看开关）；`context.py:102-103`（无标题/路径/条款时返回空串）
- 证据：`Chunk(anchor={title:'', source_uri:'', format:'txt', strategy_version:2, context_version:1})` → `prefix_for=''`、`index_text==text`，但 `context_version=1`
- 影响：plan §3.2 第 233 行要求“前缀开启且**成功生成**时为 1”；空前缀却标记 v1，会高估前缀覆盖率，运行期/重载语义不清晰
- 修复方向：仅在 `prefix_for` 非空时写 `context_version=1`；或修订契约为“前缀开启即写”并在验收指标中区分。补空 title/空 section 文档用例

**m-07 [MINOR] `keep_table_whole=False` 回退使用 `policy.size` 而非 token 预算，表格 chunk 可远超预算**

- 位置：`chunkers.py:197-199`；预算计算在 `441-462`
- 证据：`ChunkPolicy(size=800, overlap=120, max_tokens=64, context_prefix_enable=False, keep_table_whole=False)`，表格 → max chunk **781** 字符；同词窗正文 → max 62 字符（`effective_chars` 的 floor=64 生效，窗口 64）
- 影响：程序化配置可让表格切片约为 token 窗口的 12 倍；`keep_table_whole` 未接入 bootstrap/Settings（默认 True，线上 .env 不可达），因此部署风险低，但公共 ChunkPolicy 语义不一致
- 修复方向：回退窗口使用 `min(p.size, table_budget)`（或 `table_budget`）；若该开关要作为线上回滚项则接入 Settings 并补低预算测试

**m-08 [MINOR] 新增 `FINRAG_CHUNK_*` 配置校验与多项高风险分支无回归测试**

- 位置：`config.py:182-220`；`tests/test_config.py` 与全部 chunk 测试中 grep 不到任何 `FINRAG_CHUNK`/新字段校验用例
- 证据：直接构造 `Settings` 验证了 max_tokens=63、table=63、prefix-on 160、rows=0、safety=0.4、cpt=4.5、overlap 51/size100 均抛预期错误，且 max_tokens=160 + 前缀关闭可通过；但这些行为没有任何测试固化
- 影响：后续改动可悄然破坏边界校验；A5 的“回归门”无法覆盖这些分支
- 修复方向：补 Settings 参数化测试（合法/非法边界），并补 M-01/M-02/M-03/M-04/m-01..m-07 对应回归（详见 §4）

### 3.4 NOTE（5）

**N-01 [NOTE] 表格快速路径保留源行顺序，分片路径固定为 title→header→unit→data**

- 位置：`tables.py:353-403` 与 `173-177`
- 证据：整表 ≤ 预算时 `piece.text=text`（源顺序，标题/单位可能在表头后）；需切分时合成顺序固定为 title/header/unit/data
- 影响：两路径文本行序不同，下游若假设“首行必表头”可能误判；`char_exact`/anchor 字段本身可区分
- 修复方向：在模块文档/契约中明确“行序以 anchor 为准”，或增加统一的 `text_layout` 标记

**N-02 [NOTE] `cell_sep_escaped` 是全文启发式，合法全角竖线也误报**

- 位置：`tables.py:146-147`；`adapters/parsers/common.py` 的 `table_text`
- 证据：只要文本出现 `"｜"` 就加 warning，来源可能是解析器转义，也可能是单元格原文
- 影响：warning 噪声，可能挤占 ≤3 条配额；不影响数据
- 修复方向：由 parser 在发生 ASCII `|`→`｜` 替换时显式传标记，`plan_table` 不靠文本猜测

**N-03 [NOTE] `_finalize_anchor` 静默删除定位字段，且 plan 两处 `char_end` 表述冲突**

- 位置：`chunkers.py:338-345`；plan §3.2 第 267 行与 §4.6 规则 9（第 741 行）
- 证据：anchor 超限时按序删除 table_header/unit/title/sheet/format/section_path/clause；§4.6 写 `char_end=末数据行 end`，§3.2 与 M7 实现则要求包络覆盖 unit 终点
- 影响：符合 §3.2 设计但会降低引用能力；plan 表述不一致，后续维护可能回退 M7
- 修复方向：保留字段删除但记录 `anchor_truncated` 已足够；统一 plan §4.6 与 §3.2 的包络定义并补契约测试

**N-04 [NOTE] `table_plan_uncertain` 回退后失去表头/行定位能力**

- 位置：`chunkers.py:201-210`
- 证据：不确定计划统一回退 `split_windows`，保留 warning 但 anchor 无 table_header/row_start/data_char_*
- 影响：数据不丢，但引用只能定位到窗口，不能按行/表头高亮；A5 已列为残余风险
- 修复方向：检索/引用侧显式标注“表格结构不可用”；二期可增加回退表头候选字段

**N-05 [NOTE] A5 精确指标缺少可复算材料**

- 位置：`reports/chunking-agent5-acceptance.md`（验收脚本未随报告提交）；`data/finrag.db`
- 证据：仓库无 A5 的指标脚本；DB 仅 1,946 条无 `strategy_version` 的旧 anchor；82K→75 chunks、1,103 chunks、p95=631B 等无法逐项复算
- 影响：验收结论可验证性下降；本次只能做到“量级与方向一致”
- 修复方向：将验收脚本/输入清单/中间统计随报告入库（或放 reports 附件），后续复核直接复跑

## 4. 测试覆盖缺口

| # | 缺口 | 关联风险 |
|---|---|---|
| 1 | `tests` 无 `FINRAG_CHUNK_*` 校验测试 | m-08 |
| 2 | `_finalize_anchor` 只测“远超上限→截断”，未测刚好 2047/2048 后追加 warning | M-01 |
| 3 | 跨块合并测试不断言 block_index/char_start/char_end/fragment_spans 的可解析性 | M-02 |
| 4 | 无全角数字/全角小数点/全角千分位用例 | M-03 |
| 5 | 无多行表头、表内单位、表头续行用例 | M-04 |
| 6 | 无标题密集/大量标题的性能用例（现有性能门只有纯文本） | M-05 |
| 7 | TOC 用例只测“章”标题，不测条款型 TOC（空格页码） | m-01 |
| 8 | 无“仅表头+单位”表的 row/data/prefix 语义测试 | m-02 |
| 9 | 无良性长数字串（空格分隔）伪告警测试 | m-03 |
| 10 | 无“长小数跨窗口起点/终点”测试；`test_window_cut_moves_back_before_amount` 只覆盖守卫可后退的场景 | m-04 |
| 11 | 前缀测试只断言 ≤100，不断言 `index_text` 包装后总预算 | m-05 |
| 12 | 无空前缀 anchor 的 `context_version` 断言 | m-06 |
| 13 | 无 `keep_table_whole=False` + 低 token 预算组合测试 | m-07 |

现有测试中较窄的断言也建议加强：`test_anchor_json_size_and_hard_cap`（`tests/test_chunk_structure.py:155-177`）、`test_short_fragments_same_clause_merge`（同文件 39-51）、`test_header_unit_only_table_envelope_includes_unit`（`tests/test_chunk_tables.py:207-218`）。

## 5. 复核确认正常的部分

- **主路径回归**：61 passed / 1 skipped，性能 opt-in 6 passed；M1–M8 对应回归测试均通过，未观察到修复回退
- **窗口与数字守卫（常规 ASCII）**：Apple 10-K 17,197 片、max 800、0 warning；77,716 个受保护 token；早前 3,000 轮窗口 fuzz 未发现边界越界/丢失
- **表格主路径**：5,000 轮随机表重建 fuzz（剔除 title/header/unit 重复行后逐行还原）一致；83K CSV 11,569 个数值 missing/extra 均为 0；表头 73/73 重复；char_exact 0 违规
- **token/前缀**：`estimate_tokens` 10.9MB 0.118s；50,000 轮 prefix fuzz 最长 100、无残留 `[n]`；前缀确定性、store 重载、运行期关闭开关测试通过
- **anchor 常规量级**：真实 286 个 CSV anchors p95=632B；`_finalize_anchor` 通常能截到 2048B 以下（边界问题见 M-01）
- **warnings 契约**：`cap_warnings` 硬切优先、≤3 条；M4 回归测试通过
- **表格/单位/标题重复、`char_exact`、`cell_split`、`header_truncated`、`table_plan_uncertain`**：相应测试与抽查通过
- **配置校验（直接构造 Settings）**：max_tokens=63、table=63、前缀开启 160、rows=0、safety=0.4、cpt=4.5、overlap=51/size=100 均抛预期 `FINRAG_*` 错误；前缀关闭 + 160 可通过。行为正确，但未固化为测试（m-08）

## 6. 修复优先级建议

1. **先修 M-01/M-02/M-03**（契约硬上限、定位正确性、静默数值切断）：三者都能在小脚本中稳定复现，且影响对外 anchor 契约或数据完整性
2. **再修 M-04/M-05**（表头误判、标题密集性能）：分别影响表格语义与真实结构文本吞吐；M-05 只需把前缀扫描改为增量状态
3. **m-01..m-07 逐项补回归**；m-08 的 Settings 测试与 §4 的 13 项缺口一起补
4. **更新 plan/验收报告**：把 §3.2 与 §4.6 的 `char_end` 表述统一，明确空前缀 `context_version` 语义，并附可复算验收脚本

## 7. 总结（≤250 字）

BLOCKER 0、MAJOR 5、MINOR 8、NOTE 5。最严重：①_finalize_anchor 加 anchor_truncated 后超 2048B（实测 2079B）；②跨块合并 anchor 的 block/char span/fragment_spans 不可解；③全角数字日期/金额被静默切断。A5 常规语料指标多数可复现（10.9MB 0.82s、77,716 token、83K CSV 缺失 0），但“8 门全过/≤2048B”不成立，应改判条件通过并补边界回归。
