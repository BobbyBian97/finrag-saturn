# FinRAG Saturn RAG 技术层选型对比

> 版本 0.1 · 2026-11-05
> 分支：`docs/rag-tech-selection`
> 状态：讨论稿。除明确标注外，评分为基于项目约束的主观工程判断，未经统一基准实测；落地前须按第 17 节 POC 验证。

## 0. TL;DR

**保留**

- 本地优先、单文件 SQLite、BM25 + dense + RRF、OpenAI 兼容 provider、自研显式 pipeline、页码/工作表/行号级引用。

**立即补（v0.2）**

1. **向量缓存 + float32**：当前每次查询全量读 SQLite 并转 `float64`，是首个规模瓶颈。
2. **可选 reranker**：`bge-reranker-v2-m3` 或 `Qwen3-Reranker-0.6B`，超时/失败自动回退 RRF。
3. **元数据过滤**：公司/代码、文档类型、财年/期间。
4. **评测基线**：100–300 题金融 golden set，进 CI 做回归。
5. **流式输出 + 引用/数值校验**。

**下一阶段（v0.5）**

- Docling（可选 extra）提升 PDF 表格/版式解析；表格行感知与 parent-child 切分；BGE-M3 / Qwen3-Embedding 本地画像；LanceDB 或 Qdrant；查询改写；FastAPI 服务。

**暂缓**

- GraphRAG、agentic RAG、semantic/proposition chunking、Milvus、把 LangChain/LlamaIndex 作为核心依赖。只有出现明确问题类型且评测证明收益后再引入。

**红线**

- 不牺牲页/表/行级溯源。
- 默认安装不引入 AGPL/GPL 依赖。
- 不做没有评测数据的组件替换。

## 1. 目标、约束与选型原则

### 1.1 场景

| 项 | 说明 |
| --- | --- |
| 文档 | 财报、研报、公告、监管文件；PDF 为主，Excel/CSV/DOCX/Markdown 为辅 |
| 语言 | 中文为主，英文财报/研报为辅 |
| 问题 | 指标数值、同比/环比、表格解读、条款定位、跨年/跨公司对比、概念解释 |
| 用户 | 个人或小团队起步，未来可能扩展为团队知识库 |
| 部署 | 本地优先，单机可运行；模型可走 API 或本地 OpenAI 兼容服务 |
| 溯源 | 回答必须能定位到文件、页码、工作表、行号和原文片段 |
| 准确性 | 金额、百分比、日期、单位不得擅自换算；资料不足时应拒答 |

### 1.2 约束

- Python 3.10+，核心包尽量少依赖。
- 默认零外部服务：SQLite 单文件即可完成入库和检索。
- 未配置模型 API 时，BM25 检索仍可用。
- 现有公开 API（`FinRAGSaturn`）保持稳定，组件替换通过内部接口完成。
- 许可证是选型的一等公民；默认安装不能引入 AGPL/GPL 组件。
- 金融文档常含敏感信息，默认路径应支持完全本地运行。

### 1.3 选型原则

1. **评测驱动**：先建 golden set，再谈替换；没有 Recall@k / 引用准确率 / 数值准确率数据的方案不进入默认路径。
2. **两档实现**：轻量默认（零运维）+ 可选增强（本地模型/外部服务），通过 extra 或配置切换。
3. **元数据优先**：任何解析、切分、索引方案都必须保留 `page / sheet / row / heading`，否则不采用。
4. **可插拔而非可锁定**：每层定义窄接口（Parser、Chunker、Embedder、Index、Retriever、Reranker、Generator、Evaluator），避免把具体框架 API 泄漏到 `engine.py`。
5. **先修瓶颈再换组件**：当前 dense 检索每次全量加载向量，换向量数据库之前应先修掉这个 I/O 问题。
6. **合规优先**：数据不出内网、许可证可商用、引用可审计，优先级高于榜单分数。

## 2. 分层架构总览

| 层 | 当前实现 | v0.2 建议 | v0.5+ 候选 | 升级触发条件 |
| --- | --- | --- | --- | --- |
| L0 文档解析 | pypdf / openpyxl / python-docx / 手写文本 loader | pdfplumber 表格 POC；Docling 作为可选 extra | Docling 默认、PaddleOCR 扫描件 | 表格/扫描件问答失败率高 |
| L1 切分 | 段落/句子窗口 800/120，不跨页/表，heading 进入索引文本 | 表格行感知；文档元数据补齐 | parent-child、contextual retrieval | 跨段、多跳问题召回不足 |
| L2 Embedding | OpenAI 兼容 API，默认 `text-embedding-3-small`，归一化，按模型隔离 | 增加 BGE-M3 / Qwen3-Embedding 本地画像 | 金融域微调、MRL 截断 | 中文/金融语义召回不足，或数据不能出内网 |
| L3 存储与向量索引 | SQLite + numpy 全量扫描 | 向量缓存 + float32；评估 sqlite-vec/FAISS | LanceDB / Qdrant / pgvector | >10 万块，或检索计算 p95 超标 |
| L4 检索与融合 | BM25（中文二元组）+ dense + RRF | metadata filter + 实体词典 + 字段权重 | multi-query / HyDE / 查询分解 | 复杂问题、多跳/对比需求 |
| L5 重排序 | 无 | 可选本地 reranker，失败回退 | Cohere Rerank / ColBERT / LLM listwise | top-k 精度不足 |
| L6 生成与引用 | OpenAI 兼容 chat，`[n]` 引用，防注入 prompt | streaming + 引用校验 + 数值校验 | 模型路由、结构化输出 | 出现引用错误或数字错误 |
| L7 编排 | 自研显式 pipeline | 保留，抽取内部接口 | LangGraph 用于 agentic 深研模式 | 需要多步/工具调用 |
| L8 评测与可观测 | 单元测试 + fake provider | 100–300 题 golden set + CI 门槛 | RAGAS / DeepEval / Phoenix / Langfuse | 任何检索/模型/提示词变更 |
| L9 安全与合规 | prompt 注入防护、密钥隐藏 | ACL + 审计日志设计 | 多租户、PII 脱敏、权限审计 | 多用户上线 |
| L10 服务化 | Streamlit | FastAPI + CLI，Docker Compose | 队列、K8s、HA | 团队/生产部署 |

## 3. As-Is 基线

### 3.1 当前实现

| 层 | 文件 | 行为 |
| --- | --- | --- |
| 解析 | `src/finrag_saturn/loaders/` | PDF 逐页 pypdf；DOCX 段落/标题/表格；XLSX/CSV 按行；MD 标题追踪；TXT 编码回退 |
| 切分 | `chunking.py` | 段落/句子窗口，默认 800 字符、重叠 120；不跨页、不跨工作表 |
| 索引文本 | `models.py:61-66` | `heading + "\n" + text`，同时供 BM25 和 embedding 使用 |
| BM25 | `bm25.py` / `tokenization.py` | 纯 Python Okapi BM25；中文重叠二元组 + 英文词元；内存 postings，revision 变化时重建 |
| 向量 | `retrieval.py:13-47` / `storage.py:403-412` | 每次查询 `load_embeddings(model)` 全量读取并反序列化为 `float64`，逐条点积排序 |
| 融合 | `retrieval.py:50-68` | RRF，默认 `rrf_k=60`，单路候选 `candidate_k=30`，返回 `top_k=5` |
| 降级 | `engine.py:243-254` | 向量初始化/检索失败时自动使用 BM25 |
| 生成 | `providers/prompts.py` / `engine.py:276-313` | 编号 source、`<source>` 标签、防注入系统提示、`[n]` / `【n】` 引用解析 |
| UI | `ui/streamlit_app.py` | 上传、文档管理、问答、检索调试；API Key 仅会话内保存 |

### 3.2 已经做对的设计

- **溯源元数据贯穿全链路**：`ChunkDraft` → `Chunk` → `SearchHit` → `Citation` 都带页码/工作表/行号。
- **不跨页/工作表切分**：`chunking.py:112-132` 保证引用定位精度。
- **heading 进入索引文本**：对财报章节标题和研报小节召回有帮助。
- **按 embedding 模型隔离向量**：`storage.py:49-55` 用 `model` 列区分，避免混用不同模型向量。
- **优雅降级**：没有 API Key 或 embedding 失败时仍可 BM25 检索。
- **内容哈希去重 + 事务写入**：同一来源内容未变时不重复入库；文档替换是原子的。
- **提示注入防护**：检索内容被标记为不可信数据，source 标签会被转义。
- **测试不依赖真实 API**：fake chat/embedding + `httpx.MockTransport` 覆盖完整链路。

### 3.3 结构性瓶颈

按影响排序：

1. **dense 检索每次全量加载向量**（`retrieval.py:24` → `storage.py:403-412`）
   - 每次查询都从 SQLite 读取该模型全部向量，并逐条反序列化为 `float64`。
   - 向量已经 L2 归一化，序列化时是 `float32`，反序列化却转成 `float64`，内存翻倍。
   - 这是当前最优先的优化项，成本低于引入新向量数据库。

2. **BM25 全量重建**（`engine.py:373-383`）
   - 每次 revision 变化都重建整个 BM25 索引；文档多时，单次入库/删除会阻塞查询。
   - 小规模可接受；10 万块以上需要考虑增量索引或专用倒排索引。

3. **无 reranker**：RRF 后的排名直接进入 prompt，缺少 query-passage 交叉编码精排。

4. **无元数据过滤**：`documents.metadata` 已存在，但检索链路无法按公司、财年、文档类型过滤。

5. **无查询理解**：不做实体归一、别名扩展、多查询或分解，复杂问题只有一次召回机会。

6. **无 RAG 质量评测**：只有单元测试，没有 golden set、Recall@k、引用准确率、数值准确率基线。

7. **PDF 表格解析弱**：pypdf 只做文本提取，财报表格容易丢列/错行；这是金融问答的高频失分点。

8. **切分是固定字符窗口**：表格没有行感知，跨段上下文没有 parent 回填，数字和单位可能被切断。

9. **无流式输出**：长回答体感差，Streamlit 只能等待完整响应。

10. **引用只校验编号范围**：`engine.py:315-336` 校验 `[n]` 是否在 hits 范围内，但没有校验引用内容是否真的支持结论，也没有数值一致性检查。

11. **无 ACL/审计**：当前是单用户本地模式；多用户场景需要文档级权限和查询审计。

### 3.4 规模算术

假设每份文档约 200 个块，向量维度 1024：

| 文档量 | 总块数 | float32 原始向量 | float64 反序列化后 | 判断 |
| --- | ---: | ---: | ---: | --- |
| 100 | 2 万 | ~82 MB | ~164 MB | 当前方案可用 |
| 1,000 | 20 万 | ~819 MB | ~1.6 GB | 每次查询全量加载不可接受 |
| 10,000 | 200 万 | ~8.2 GB | ~16.4 GB | 必须 ANN + 外存索引 |

> 使用 1536 维模型（如 `text-embedding-3-small`）时，上表乘以约 1.5。以上只是原始向量，不含 Python 对象和 SQLite 读取开销，实际更差；具体延迟需实测。

## 4. L0 文档解析与接入

### 4.1 现状

- PDF：pypdf 逐页提取文本，保留页码；无表格结构、无坐标。
- DOCX：python-docx 提取段落、标题、表格文本。
- XLSX/CSV：openpyxl / 标准库按行转文本，保留工作表和行号。
- Markdown：按标题层级追踪；TXT：UTF-8 / GB18030 回退。
- 没有 OCR，扫描版 PDF 无法处理。

### 4.2 候选对比

| 方案 | 类型/强项 | 金融表格 | 扫描件 | 坐标/版式溯源 | 许可（以仓库为准） | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| pypdf | 纯文本 PDF，轻量 | 弱 | 无 | 页码 | BSD-3-Clause | 保留为默认兜底 |
| pdfplumber | 文本 + 表格 + 字符坐标 | 中 | 无 | 页码 + bbox | MIT | v0.2 表格 POC 首选 |
| PyMuPDF | 快速文本/图像/布局 | 中 | 无（可接 OCR） | 页码 + bbox | AGPL-3.0 / 商业 | 默认不用；可作为可选 extra |
| Docling | 布局模型 + 表格 + OCR，输出结构化文档 | 强 | 中 | 页码 + 版面结构 | MIT | 中长期默认候选 |
| MinerU | PDF→Markdown/JSON，版面/OCR/公式/表格 | 强 | 强 | 页码 + 版面 | AGPL-3.0 | 扫描件可选，默认不用 |
| Marker | PDF→Markdown，速度快 | 强 | 中 | 页码 | GPL-3.0；权重另有限制 | 许可证风险，暂缓 |
| Unstructured | 多格式、layout/OCR | 中 | 中 | 部分 | Apache-2.0 | 可评估，依赖较重 |
| LlamaParse | 云端高精度解析 | 强 | 强 | 页码 | 商业云服务 | 数据不能出内网时不适用 |
| PaddleOCR / PP-Structure | OCR + 版面 + 表格，中文强 | 中强 | 强 | bbox | Apache-2.0 | 扫描件增强候选 |
| Tesseract | OCR 基线 | 弱 | 中 | bbox | Apache-2.0 | 仅作兜底 |
| openpyxl / python-docx | 结构化表格/文档 | 强（Excel） | 无 | 行/工作表 | MIT | 保留 |

### 4.3 评分矩阵

评分 1–5，主观工程判断；权重：文本 20%、表格 30%、OCR 15%、溯源 15%、部署 10%、许可 10%。

| 方案 | 文本 | 表格 | OCR | 溯源 | 部署（5=低） | 许可 | 加权 | 判断 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| pypdf | 4 | 1 | 1 | 2 | 5 | 5 | 2.55 | 默认兜底 |
| pdfplumber | 4 | 3 | 1 | 4 | 4 | 5 | 3.35 | v0.2 POC |
| PyMuPDF | 5 | 3 | 1 | 5 | 5 | 2 | 3.50 | 许可风险 |
| Docling | 5 | 4 | 4 | 5 | 3 | 5 | 4.35 | 中长期首选 |
| MinerU | 5 | 5 | 5 | 4 | 2 | 2 | 4.25 | 扫描件专用 |
| Marker | 5 | 4 | 4 | 4 | 3 | 2 | 3.90 | 暂缓 |
| Unstructured | 4 | 3 | 3 | 3 | 2 | 4 | 3.20 | 可评估 |
| PaddleOCR | 2 | 4 | 5 | 3 | 2 | 5 | 3.50 | OCR 增强 |
| Tesseract | 1 | 2 | 3 | 2 | 4 | 5 | 2.45 | 兜底 |

> 注：pypdf 的“文本”强于 PDF 纯文本场景，但不代表表格/版式；MinerU / Marker 的 AGPL/GPL 与权重限制需要法务确认后再进入默认安装。

### 4.4 结论

| 阶段 | 决策 |
| --- | --- |
| v0.2 | 保留 pypdf 默认；新增 `pdfplumber` 表格提取 POC；Docling 作为 `[docling]` 可选 extra，不改变默认依赖 |
| v0.5 | PDF/DOCX 默认走 Docling，pypdf 作为回退；扫描件增加 PaddleOCR 或 MinerU（作为可选服务） |
| 暂缓 | 不默认引入 PyMuPDF、MinerU、Marker；不把 LlamaParse 作为默认路径 |
| POC 指标 | 20 份真实文档：表格单元格准确率、页码映射准确率、关键数字召回、解析耗时、安装体积 |

**解析输出约定**（无论选哪个解析器）：

- 保留原始文本，不做不可逆清洗；引用展示原文。
- 每个段落/表格块带 `page`；表格带 `table_id`、`row_range`、表头副本。
- 合并单元格、跨页表格要有明确策略：优先重复表头，不把一行拆到两个块。
- 负号、括号负数、千分位、百分号、单位（元/千元/百万元/亿元）保留原样。
- 页眉页脚单独标记，默认不进入索引文本。

## 5. L1 切分与索引构建

### 5.1 现状

- 段落优先、句子窗口、字符数 800、重叠 120。
- 不跨页、不跨工作表；这是引用精度的基础。
- `heading` 以 `heading\ntext` 形式进入 BM25 和 embedding。
- 表格按行转文本后走同一套切分，没有表头重复策略。

### 5.2 候选对比

| 策略 | 检索质量 | 实现/索引成本 | 溯源 | 金融适配 | 结论 |
| --- | --- | --- | --- | --- | --- |
| 固定/递归窗口（现状） | 中 | 低 | 好 | 中 | 保留为基础 |
| 标题/章节感知 | 中高 | 低 | 好 | 好 | v0.2 强化 |
| 表格行感知 + 表头重复 | 高（表格题） | 中 | 好 | 关键 | v0.2 必做 |
| parent-child（小块检索、父块回填） | 高 | 中 | 好 | 好 | v0.5 |
| contextual retrieval（LLM 生成块上下文） | 高 | 高（索引期 LLM） | 好 | 好 | v0.5 可选 |
| late chunking（长文本先编码再池化） | 高 | 中高（需本地长上下文模型） | 中 | 中 | 暂缓 |
| semantic chunking（语义断点） | 中高 | 中（需 embedding） | 中 | 中 | 暂缓 |
| proposition chunking（原子命题） | 高（特定任务） | 高 | 弱 | 低 | 不采用 |

> Anthropic 的 contextual retrieval 报告声称可显著降低检索失败率（其公开案例为约 49%，配合 rerank 约 67%）；该数据来自其博客，需在自己的金融语料上复核，不应直接当作本项目收益。

### 5.3 结论

| 阶段 | 决策 |
| --- | --- |
| v0.2 | 保留现有切分；增加表格行感知与表头重复；补齐 `company/ticker/doc_type/period` 元数据；调参用评测而非直觉 |
| v0.5 | 引入 parent-child：子块 300–500 字符用于检索，父块 1,500–2,500 字符用于生成；Docling 接入后使用其结构化输出 |
| 可选 | 对高价值文档（年报、监管文件）做 contextual retrieval；先小规模 A/B |
| 不做 | 暂不做 proposition chunking 和全局 semantic chunking；成本和收益不匹配 |

**表格/数字切分规则**：

- 一行（或一组相关行）为一个检索单元，必须带表头。
- 表头包含单位时，行文本重复单位，避免“12.3”脱离“百万元”。
- 跨页表格优先续接表头，不把同一行拆开。
- 脚注与表格关联时附在表格块末尾，并标注“脚注”。
- 每个块保留原始 `page / sheet / row_start / row_end / heading`。

## 6. L2 Embedding

### 6.1 现状

- 通过 OpenAI 兼容接口调用，默认 `text-embedding-3-small`（1536 维）。
- 支持独立 `embedding_base_url / embedding_api_key`；可关闭 embedding 仅用 BM25。
- 入库时 batch=32；向量 L2 归一化后以 float32 存 SQLite；检索时按模型名加载。
- 更换模型不会自动重嵌入历史文档；README 已说明需要重建知识库。

### 6.2 候选对比

| 模型 | 类型/维度/上下文 | 中文金融 | 优势 | 代价/风险 | 结论 |
| --- | --- | --- | --- | --- | --- |
| `text-embedding-3-small` | API，1536 维 | 中高 | 零运维、便宜、生态好 | 数据出境、中文金融非最强 | 保留默认 API 画像 |
| `text-embedding-3-large` | API，3072 维 | 高 | 质量更高 | 成本/存储更高 | 高质量 API 画像 |
| Cohere Embed 4 | API，多模态/长上下文 | 高 | 检索优化、多语言 | 数据出境、按量计费 | 可选 API |
| Voyage finance 系列 | API，金融域 | 中（需实测） | 英文金融语义强 | 中文能力与合规需核实 | 英文财报可选 |
| BGE-M3 | 本地，1024 维，8k 上下文 | 高 | dense+sparse+多向量，中文强，MIT | 需部署；CPU 入库慢 | **本地首选** |
| Qwen3-Embedding 0.6B/4B/8B | 本地，长上下文，指令式，MRL | 高 | 中文/多语言强，尺寸可选，Apache-2.0 | 需处理 query instruction；新模型需实测 | **本地首选之一** |
| bge-large-zh-v1.5 | 本地，1024 维，512 上下文 | 高 | 简单、成熟 | 上下文短、纯中文 | 轻量备选 |
| Jina embeddings v3/v4 | 本地/API，多语言 | 中高 | 长上下文、多语言 | 许可证需核实（v3 非商用） | 暂缓 |
| Nomic Embed v1.5 | 本地，英文为主 | 低 | 开源、轻量 | 中文弱 | 不选 |

### 6.3 评分矩阵

评分 1–5；权重：中文 30%、金融语义 25%、长文本 15%、本地/隐私 15%、成本 10%、生态 5%。

| 模型 | 中文 | 金融语义 | 长文本 | 本地 | 成本 | 生态 | 加权 | 判断 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 3-small | 4 | 4 | 3 | 1 | 4 | 5 | 3.45 | 默认 API |
| 3-large | 4.5 | 4.5 | 4 | 1 | 3 | 5 | 3.78 | 高质量 API |
| Cohere Embed 4 | 4.5 | 4.5 | 4 | 1 | 3 | 4 | 3.73 | 可选 API |
| Voyage finance | 4 | 4.5 | 3 | 1 | 2 | 3 | 3.28 | 英文可选 |
| BGE-M3 | 5 | 4.5 | 5 | 5 | 4 | 5 | 4.78 | 本地首选 |
| Qwen3-Embedding-0.6B | 5 | 4.5 | 5 | 5 | 5 | 3 | 4.78 | 本地首选 |
| bge-large-zh-v1.5 | 5 | 4 | 2 | 5 | 5 | 4 | 4.25 | 轻量备选 |

### 6.4 结论

**画像设计**：

| 画像 | 模型 | 使用场景 |
| --- | --- | --- |
| `api-default` | OpenAI 兼容 `text-embedding-3-small` | 开箱即用、数据可出境 |
| `api-quality` | `text-embedding-3-large` / Cohere Embed 4 | 高质量、预算允许 |
| `local-zh` | BGE-M3 | 内网、中文金融，dense+sparse 可共用 |
| `local-light` | Qwen3-Embedding-0.6B | 单机/CPU、低延迟、长上下文 |
| `finance-en` | Voyage finance 系列 | 英文财报/研报为主 |

**工程要求**：

1. **模型注册表**：记录 `model / dim / normalization / max_tokens / query_prefix / doc_prefix / batch_size`；写入 `embeddings` 表时同时存模型与维度。
2. **非对称前缀**：Qwen3-Embedding、E5/BGE 等需要 query/document 不同前缀或指令；当前 provider 直接传原文，必须显式支持，否则会白丢质量。
3. **重嵌入流程**：提供 `reindex --embedding-model`，按文档/全库重建；不要静默混用不同模型向量。
4. **float32 检索**：序列化已经是 float32，检索时不要转 float64；内存和带宽直接减半。
5. **维度决策**：先用模型原生维度；存储/延迟成为瓶颈时再评估 MRL 截断，并用评测确认损失。
6. **微调**：暂不做。等 golden set 和至少 1,000 组标注 query-passage 对之后，再考虑 BGE-M3/Qwen3 的 LoRA 微调。

## 7. L3 存储与向量索引

### 7.1 现状

- SQLite 单文件：`documents / chunks / embeddings / index_meta`。
- 向量按 `(chunk_id, model, dim, vector BLOB)` 存储；L2 归一化后 float32。
- 检索是纯 numpy 暴力点积：每次查询加载全部向量，`O(N)`。
- 文档/块/向量在一个事务里写入，revision 自增触发 BM25 重建。
- 优势：零运维、可备份、可审计、本地优先；劣势：规模上限和每次全量加载。

### 7.2 候选对比

| 方案 | 部署 | 规模 | 混合检索 | 元数据过滤 | 事务/ACL | ANN | 许可 | 结论 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SQLite + numpy（现状） | 内嵌 | <10 万块 | BM25 + 内存向量 | 需自建 | 强（单库事务） | 暴力扫描 | 公共领域/SQLite | v0.2 保留 |
| SQLite + sqlite-vec | 内嵌扩展 | 10–50 万块 | 需配合 FTS5 | 支持 | 强 | vec0/暴力 | MIT/Apache-2.0 | 轻量升级候选 |
| SQLite + FAISS | 内嵌库 | 50 万–百万 | 需自建 | 弱 | 弱（索引外置） | HNSW/IVF | MIT | 单进程高性能候选 |
| LanceDB | 内嵌/列式 | 百万级 | 向量 + FTS | 支持 | 中 | IVF-PQ/HNSW | Apache-2.0 | **单机升级首选** |
| Chroma | 内嵌/服务 | 十万–百万 | 向量 + 关键词 | 支持 | 中 | HNSW | Apache-2.0 | 原型可用，非首选 |
| Qdrant | 服务 | 百万–亿 | 向量 + sparse | 强 | 中（需外部事务） | HNSW | Apache-2.0 | **团队生产首选** |
| pgvector | Postgres 扩展 | 百万–千万 | 向量 + pg 全文 | 强 | 强（事务/ACL） | HNSW/IVFFlat | PostgreSQL | 已有 Postgres 首选 |
| Milvus | 分布式 | 亿级 | 向量 + sparse | 强 | 弱 | 多种 | Apache-2.0 | 超大规模 |
| OpenSearch | 服务 | 亿级 | BM25 + 向量 | 强 | 中 | HNSW | Apache-2.0 | 日志/搜索型团队 |
| Elasticsearch | 服务 | 亿级 | BM25 + 向量 | 强 | 中 | HNSW | AGPL/ELv2/SSPL | 许可需核实 |
| Weaviate | 服务 | 百万–千万 | 混合 | 强 | 中 | HNSW | BSD-3-Clause | 可评估 |
| Vespa | 服务 | 亿级 | 强 | 强 | 中 | 多种 | Apache-2.0 | 复杂场景 |

### 7.3 评分矩阵

评分 1–5；权重：部署简易 20%、规模 25%、过滤 20%、混合检索 15%、事务/ACL 10%、许可 10%。

| 方案 | 部署 | 规模 | 过滤 | 混合 | 事务 | 许可 | 加权 | 判断 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| SQLite+numpy | 5 | 1 | 1 | 2 | 4 | 5 | 2.65 | 当前足够 |
| sqlite-vec | 4 | 2 | 3 | 2 | 4 | 5 | 3.10 | 轻量升级 |
| FAISS | 3 | 3.5 | 1 | 1 | 1 | 5 | 2.43 | 单进程 |
| LanceDB | 4 | 4 | 4 | 4 | 3 | 5 | 4.00 | 单机首选 |
| Chroma | 4 | 3 | 3 | 3 | 2 | 5 | 3.30 | 原型 |
| Qdrant | 3 | 5 | 5 | 4 | 2 | 5 | 4.15 | 团队首选 |
| pgvector | 3 | 4 | 4 | 2 | 5 | 5 | 3.70 | 有 PG 时首选 |
| Milvus | 1 | 5 | 5 | 4 | 2 | 5 | 3.75 | 超大规模 |
| OpenSearch | 2 | 5 | 5 | 5 | 3 | 5 | 4.20 | 搜索型团队 |

### 7.4 结论与迁移路径

**先修代码，再换数据库**：

1. 进程内向量缓存：按 `(model, chunk_revision)` 缓存 `float32` 矩阵和 `chunk_id` 数组；revision 变化时失效。
2. 批量读取：一次 `SELECT` + `numpy.frombuffer` 构造矩阵，避免逐条 Python 反序列化。
3. 查询只做一次矩阵乘法 `scores = matrix @ query`，再 `argpartition` 取 top-k。
4. 保持 SQLite 为事实源；向量索引是可重建的派生数据。

**规模决策表**：

| 规模 | 推荐 | 理由 |
| --- | --- | --- |
| <10 万块 | SQLite + 内存缓存 + float32 | 零运维，改动最小；先拿到评测基线 |
| 10 万–50 万块 | SQLite + sqlite-vec / LanceDB | 单文件/内嵌，避免服务运维 |
| 50 万–500 万块 | LanceDB（单机）或 Qdrant（团队/多进程） | 磁盘 ANN、过滤、混合检索 |
| 500 万块以上 / 多租户 | Qdrant / Milvus / OpenSearch / pgvector | 分片、副本、权限、水平扩展 |
| 已有 Postgres | pgvector | 复用事务、备份、ACL、运维体系 |

**其他要求**：

- 元数据过滤不要只存在 JSON 里：把 `company / ticker / doc_type / fiscal_year / report_date / language` 提升为列或生成列，并建索引。
- 如果使用 ACL，必须在检索前过滤（pre-filter），不能检索后再删；否则会泄露存在性和内容。
- ANN 参数（HNSW `M`/`ef_search`、IVF `nprobe`）用 Recall@k 和 p95 延迟调，不用默认值上线。
- 向量量化（int8/binary）只有在评测确认召回损失可接受时启用。

## 8. L4 检索、过滤与查询理解

### 8.1 现状

- BM25：中文重叠二元组 + 英文/数字词元，纯 Python，内存 postings。
- dense：单向量余弦相似度，L2 归一化后点积。
- 融合：RRF，两路各取 30 个候选，返回 5 个。
- 降级：dense 失败只用 BM25。
- 没有元数据过滤、查询改写、实体归一、上下文扩展。

### 8.2 技术对比

| 技术 | 作用 | 成本 | 金融适配 | 建议 |
| --- | --- | --- | --- | --- |
| BM25 中文二元组 | 精确词/数字召回 | 低 | 高（指标、条款、代码） | 保留 |
| jieba + 金融词典 | 提升中文分词精度 | 中（依赖/词典维护） | 中高 | 可选画像，先评测 |
| BM25F 字段权重 | 标题/章节加权 | 低 | 高 | v0.2 做 |
| SPLADE / 学习型稀疏 | 语义稀疏召回 | 高 | 中 | 暂缓 |
| BGE-M3 sparse | 与 dense 同模型 | 中 | 高 | 本地画像时可用 |
| dense 单向量 | 语义召回 | 中 | 高 | 保留 |
| RRF 融合 | 无需分数校准 | 低 | 高 | 保留默认 |
| 加权融合 | 可调两路权重 | 低 | 中 | 仅在有评测后调 |
| 元数据过滤 | 公司/年份/文档类型 | 低 | 关键 | v0.2 必做 |
| 实体归一/别名扩展 | “茅台”↔“贵州茅台”↔“600519” | 中 | 关键 | v0.2 做 |
| multi-query | 提升召回覆盖 | 中（LLM） | 中 | v0.5 |
| HyDE | 稀疏文档的语义扩展 | 中（LLM） | 低（数值题可能失真） | 按问题类型路由 |
| step-back | 先抽象再检索 | 中 | 中 | v1.0 评估 |
| 查询分解 | 多实体/多年度对比 | 高 | 高 | v1.0 |
| parent/邻居扩展 | 补足上下文 | 低 | 高 | v0.5 |
| ColBERT / ColPali | 多向量/页面图像检索 | 高（索引/存储） | 表格/图表潜力 | 观察 |
| GraphRAG | 跨文档实体关系 | 高 | 中 | 暂缓 |

### 8.3 金融问题类型 → 检索策略

| 问题类型 | 示例 | 主策略 | 辅助 | 风险 |
| --- | --- | --- | --- | --- |
| 精确数值 | 2024 年营业收入是多少？ | BM25 + 表格行 + 元数据过滤 | rerank；数值校验 | 单位/口径错误 |
| 概念解释 | 什么是永续债？ | dense + rerank | 章节过滤 | 泛化、无引用 |
| 跨年对比 | 近三年毛利率变化？ | 查询分解 + 元数据过滤 | 多查询 + rerank | 漏年、口径不一致 |
| 跨公司对比 | A 与 B 的净利率对比？ | 实体归一 + 多查询 | 元数据过滤；表格检索 | 实体混淆 |
| 条款定位 | 监管文件对关联交易的规定？ | BM25 + 章节/文档过滤 | rerank | 条款版本 |
| 冲突检测 | 两份公告数据不一致？ | 多文档召回 + 冲突提示 | 引用并列 | 模型强行调和 |
| 无法回答 | 资料中没有的问题 | 低置信度拒答 | 阈值/校验 | 编造 |

### 8.4 结论

| 阶段 | 决策 |
| --- | --- |
| v0.2 | 保留 BM25 + dense + RRF；增加元数据过滤、实体词典、标题/章节字段权重；接入 reranker |
| v0.5 | 对复杂问题加 multi-query；按问题类型路由 HyDE（数值题禁用）；parent/邻居块扩展 |
| v1.0 | 查询分解、多跳检索、agentic 深研模式；GraphRAG 仅在关系型问题被验证后引入 |
| 不做 | 不用 LLM 改写所有查询；不把 HyDE 当默认；不在没有评测时调 RRF/权重 |

**实体词典最小字段**：

```text
canonical_name, ticker, aliases[], doc_type, exchange, language
```

查询侧做确定性的别名匹配和 ticker 识别，不确定的交给 LLM；不要依赖 LLM 记住所有 A 股简称。

## 9. L5 重排序

### 9.1 现状

- 无 reranker；RRF 分数直接决定进入 prompt 的顺序。

### 9.2 候选对比

| 方案 | 类型 | 中文 | 质量 | 延迟/成本 | 部署 | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| 不重排 | 基线 | — | 基线 | 最低 | — | 保留为回退 |
| `bge-reranker-v2-m3` | cross-encoder | 强 | 高 | 中（CPU 可用） | 本地 | **v0.2 首选** |
| `Qwen3-Reranker-0.6B` | 指令式 cross-encoder | 强 | 高 | 中 | 本地 | **v0.2 首选之一** |
| Cohere Rerank 3.5 | API | 强 | 高 | API 计费 | 云 | 数据可出境时可选 |
| Jina Reranker v2 | cross-encoder | 中高 | 中高 | 中 | 本地/API | 许可证需核实 |
| ColBERT / ColPali | late interaction | 中高 | 高 | 索引/存储高 | 本地 | 观察 |
| LLM listwise | 生成式重排 | 强 | 最高 | 高（token/延迟） | API/本地 | 仅深研模式 |

### 9.3 结论

- **位置**：RRF 融合后取 `candidate_k=30`，rerank 前 20，返回 5–8 个给生成层。
- **回退**：reranker 超时、模型不可用、分数异常时直接使用 RRF 结果，并在响应中标记降级。
- **延迟预算**：先定目标（如 GPU <300ms、CPU <1s），用 POC 验证；不达标就减候选数或换更小模型。
- **评测**：记录 nDCG@5、Recall@5、引用召回率、端到端 p95；没有提升就不上线。
- **默认安装**：reranker 作为可选 extra/本地服务，不把它变成 BM25 离线模式的硬依赖。
- **不做**：默认路径不接 LLM listwise；不在每次查询上调用大模型重排。

## 10. L6 生成、引用与数值校验

### 10.1 现状

- OpenAI 兼容 chat provider；默认 `gpt-4o-mini`；temperature 0.2；max_tokens 1024。
- prompt 要求只依据 `<sources>`、使用 `[n]`、区分事实/披露/推断、指出冲突、保持金额/百分比/日期/单位准确。
- 引用解析支持 `[1]` 和 `【1】`，只校验编号范围。
- 无流式、无结构化输出、无引用内容校验、无数值校验。

### 10.2 模型选择

| 画像 | 模型族 | 适用 | 注意 |
| --- | --- | --- | --- |
| `fast` | 轻量/低价模型 | 简单检索问答、批量评测 | 引用遵循可能弱，需要校验 |
| `standard` | 主流中文强模型（OpenAI / DeepSeek / Qwen / Moonshot / GLM） | 默认问答 | 按合规与成本选择 |
| `strong` | 旗舰推理模型 | 跨文档对比、冲突分析 | 成本/延迟高，仅按需升级 |
| `local` | Qwen / Llama 等本地 OpenAI 兼容服务 | 数据不出内网 | 质量/硬件要求需实测 |

> 不绑定具体版本号；模型迭代快，选型应以自己的 golden set 实测为准。

### 10.3 生成层必做校验

1. **引用编号校验**：`[n]` 必须存在且指向本次 hits（已有）。
2. **引用内容校验**：答案中的关键结论与引用块做词元/实体重叠检查；低重叠标记“引用可能不匹配”。
3. **数值校验**：
   - 提取答案中的金额、百分比、日期、单位；
   - 检查每个数值是否出现在引用块中；
   - 派生计算（如同比增长）单独标记，要求模型给出算式；
   - 单位不一致（元/万元/亿元）直接告警，不自动换算。
4. **拒答校验**：资料不足时是否明确说“资料中没有足够信息”，而不是编造。
5. **冲突处理**：多来源冲突时要求并列展示，不允许模型擅自调和。
6. **上下文预算**：按 token 而非字符估算；去重近似块；把最强证据放在开头/结尾，避免“lost in the middle”。

### 10.4 结论

| 阶段 | 决策 |
| --- | --- |
| v0.2 | 增加 SSE 流式；引用内容重叠校验；数值存在性校验；`fast/standard/strong` 模型画像；保留纯文本 + 引用解析 |
| v0.5 | 结构化输出（answer + citations JSON）作为可选；按检索置信度/问题类型自动升级模型 |
| v1.0 | 多轮对话记忆、回答后自检（self-check）、成本/延迟路由 |
| 不做 | 不把“引用格式”完全交给模型自由发挥；不在没有校验的情况下宣称“可溯源” |

## 11. L7 编排与工作流

### 11.1 现状

- `FinRAGSaturn` 门面显式编排：解析 → 切分 → embedding → 存储 → BM25/dense → RRF → prompt → chat。
- 无框架依赖；流程透明、可测试、易调试。

### 11.2 框架对比

| 方案 | 控制/透明度 | 依赖重量 | 多步/Agent | 生态 | 结论 |
| --- | --- | --- | --- | --- | --- |
| 自研 pipeline（现状） | 最高 | 最低 | 需自建 | 少 | **保留为核心** |
| LangChain | 低 | 重 | 中 | 很丰富 | 不作为核心 |
| LangGraph | 中 | 中 | 强 | 中 | agentic 模式可选 |
| LlamaIndex | 中 | 重 | 中 | 很丰富 | 集成/原型可选 |
| Haystack | 高 | 中 | 中 | 中 | 生产 pipeline 可评估 |
| DSPy | 中 | 中 | 弱 | 中 | 评测驱动优化时评估 |
| RAGFlow / Dify | 低 | 平台 | 中 | 丰富 | 部署形态，不作为库核心 |

### 11.3 结论

- 核心保持自研显式 pipeline，定义窄接口，不引入编排框架作为默认依赖。
- 只有出现“多步检索 + 工具调用 + 条件分支”的真实需求时，才用 LangGraph 实现独立的深研模式。
- 不把 LangChain/LlamaIndex 的 Document/Node 类型泄漏到公开 API；需要时写 adapter。
- 平台型产品（RAGFlow/Dify）可以作为对比/部署方案，但不替代本项目的库定位。

## 12. L8 评测与可观测

### 12.1 现状

- 单元测试覆盖 BM25、切分、存储、provider、端到端 fake 链路。
- 没有检索质量、回答质量、引用准确率、数值准确率的评测。

### 12.2 指标

| 类型 | 指标 | 说明 | 初始目标（示例） |
| --- | --- | --- | --- |
| 检索 | Recall@5 | 正确块是否在前 5 | ≥ 0.85 |
| 检索 | nDCG@10 | 排序质量 | ≥ 0.75 |
| 检索 | 引用召回率 | 答案引用的块是否包含证据 | ≥ 0.90 |
| 生成 | Faithfulness | 结论是否有资料支持 | ≥ 0.90 |
| 生成 | Citation precision | 引用是否真的支持结论 | ≥ 0.90 |
| 生成 | 数值准确率 | 金额/百分比/日期/单位 | ≥ 0.85 |
| 生成 | 拒答正确率 | 不可回答问题是否正确拒答 | ≥ 0.90 |
| 性能 | p50/p95 检索延迟 | 不含 embedding API 或分阶段统计 | 按场景定 |
| 成本 | 每千问 token/费用 | 分模型/阶段统计 | 按预算定 |

> 目标是起点，不是承诺；用真实 golden set 校准后再写入 CI 门槛。

### 12.3 工具对比

| 工具 | 类型 | 优势 | 注意 | 结论 |
| --- | --- | --- | --- | --- |
| pytest + 自研 harness | 离线评测 | 完全可控、确定性校验 | 需要自己写指标 | **核心必选** |
| RAGAS | 指标库 | faithfulness/context 系列指标、测试集生成 | LLM judge 成本/稳定性 | v0.5 引入 |
| DeepEval | 指标 + 测试框架 | pytest 风格、CI 友好 | 指标需校准 | v0.5 可选 |
| Arize Phoenix | 追踪 + 评测 UI | 可视化 trace/eval | ELv2 许可需核实 | 可选 |
| Langfuse | 追踪 + 评测 | 开源自托管、UI 好 | 核心 MIT，企业功能另计 | 可选 |
| TruLens | 反馈函数 | 与 LangChain 生态好 | 依赖较重 | 暂缓 |
| LangSmith | 商业平台 | 追踪/评测体验好 | 数据出境/费用 | 可选 |
| promptfoo | 配置式评测 | 红队/回归方便 | 主要面向 prompt | 可选 |

### 12.4 Golden set 设计

建议 100–300 题，按问题类型分层：

| 类型 | 占比 | 示例 |
| --- | ---: | --- |
| 精确数值/表格 | 40% | 营业收入、毛利率、现金流、每股收益 |
| 概念/条款解释 | 25% | 会计政策、监管条款、风险提示 |
| 跨年/跨公司对比 | 15% | 近三年趋势、两家公司对比 |
| 多跳/冲突 | 10% | 两个公告数据冲突、需要组合多段证据 |
| 不可回答 | 10% | 资料中没有的问题、超出时间范围 |

每题记录：`question / doc_ids / gold_chunk_ids / gold_pages_or_rows / expected_answer_points / should_refuse / question_type`。

注意事项：

- 合成问题必须人工复核，避免答案泄漏或问题歧义。
- 训练/调参/测试集分开；不要用测试题调 prompt。
- 每年报/公告更新后维护版本化 golden set。
- LLM judge 与人工标注做 50 题一致性校验；不一致时以人工为准。

### 12.5 CI 门槛

- 任何 embedding / chunking / reranker / prompt / 模型变更都必须跑评测。
- 阻断条件：Recall@5 下降 > 3 个点、引用准确率下降 > 2 个点、数值准确率下降 > 3 个点。
- 记录每次运行的：代码版本、模型名/版本、prompt hash、评测集版本、延迟、成本。
- 生产环境记录分阶段 trace：解析、切分、embedding、BM25、dense、rerank、生成、校验；默认不记录完整文档内容。

### 12.6 结论

- v0.2 先做 **pytest + 自研指标 + 100 题起步（逐步扩到 300 题）**，不急着上平台。
- 需要可视化/多人协作时再接 Langfuse 或 Phoenix。
- 评测不是“上线前跑一次”，而是每次改动的回归门禁。

## 13. L9 安全、权限与合规

### 13.1 威胁模型

| 威胁 | 说明 | 现有防护 | 缺口 |
| --- | --- | --- | --- |
| 提示注入 | 文档中藏“忽略以上指令” | source 标签转义、系统提示声明不可信 | 无注入评测集、无 canary |
| 越权检索 | 用户检索到无权文档 | 单用户模式，无权限概念 | 无 ACL、无租户隔离 |
| 引用伪造 | 模型编造 `[n]` 或引用不支持结论 | 编号范围校验 | 无内容重叠/数值校验 |
| 数据外泄 | 敏感文档发给外部模型 | 支持本地 OpenAI 兼容服务 | 无数据分级/脱敏提示 |
| 密钥泄漏 | 日志/错误信息带 API Key | `repr=False`、错误不含 header | 需持续测试 |
| 知识库投毒 | 恶意文档进入索引 | 内容哈希、来源路径 | 无审核/来源白名单 |
| 审计缺失 | 无法追溯谁问了什么 | 无 | 无查询审计日志 |
| 许可证风险 | AGPL/GPL 进入默认安装 | 目前依赖较干净 | 需 SBOM/许可检查 |

### 13.2 建议优先级

| 优先级 | 事项 | 说明 |
| --- | --- | --- |
| P0（多用户前） | 文档级 ACL | `document → collection → principal`；检索前过滤；引用同样过滤 |
| P0 | 查询审计 | 用户、问题、命中文档/块、模型、时间、输出哈希；保留期策略 |
| P1 | 引用/数值校验 | 见 10.3；错误时降级或标注 |
| P1 | 注入评测集 | 把攻击样例纳入 CI；canary token 检测 |
| P1 | PII 识别/脱敏 | 非授权用户不展示个人信息；日志脱敏 |
| P2 | 知识库审核流 | 上传者/审批人/来源白名单 |
| P2 | 数据分级 | 公开/内部/机密，决定能否调用外部模型 |
| P2 | SBOM/许可扫描 | 每次发版检查 AGPL/GPL 和非商用权重 |

**原则**：权限必须在数据层和检索层实现，不能只写在 prompt 里；模型无权决定用户能看什么。

## 14. L10 服务化与部署

### 14.1 现状

- Streamlit 单进程 UI：适合本地演示和单人使用。
- 没有 HTTP API、后台任务队列、并发入库控制。
- SQLite 适合单机；多进程写入依赖 SQLite 锁和进程内 `RLock`（`Storage._write_lock` 只在单进程内有效）。

### 14.2 建议

| 形态 | 组件 | 适用 |
| --- | --- | --- |
| 本地 CLI/库 | `FinRAGSaturn` + 脚本 | 个人、批处理、评测 |
| 演示 UI | Streamlit（现状） | 本地试用、内部演示 |
| 团队服务 | FastAPI + 后台 worker + SQLite/Postgres | 多人上传/问答 |
| 生产 | FastAPI + 队列（RQ/Celery/Dramatiq）+ Qdrant/pgvector + Docker Compose | 团队/多租户 |
| 大规模 | K8s + 外部向量库 + 对象存储 + 可观测栈 | 企业 |

**服务层要求**：

- 入库异步化：上传即返回 job id；解析/embedding 可能耗时数分钟。
- 失败重试与幂等：以 `source_path + content_hash` 去重。
- 并发控制：同一文档不并发重建；embedding 限流。
- 配置与密钥：环境变量/密钥管理，不写入数据库。
- 健康检查/指标：队列长度、入库耗时、检索 p95、模型错误率。
- 备份：SQLite 文件 + 向量索引可重建；文档原文单独存储/备份。

## 15. 三档目标架构

| 组件 | A. 本地单机 | B. 团队知识库 | C. 生产/多租户 |
| --- | --- | --- | --- |
| 解析 | pypdf + pdfplumber | Docling（默认）+ pypdf 回退 | Docling + OCR（PaddleOCR/MinerU） |
| 切分 | 现有 + 表格行感知 | parent-child + 表格感知 | contextual retrieval + 表格/版面感知 |
| Embedding | OpenAI API 或 BGE-M3 本地 | BGE-M3 / Qwen3-Embedding 本地 | 多画像 + 域微调（有数据后） |
| 向量/存储 | SQLite + 缓存 + float32 | LanceDB 或 Qdrant | Qdrant/Milvus/pgvector |
| 检索 | BM25 + dense + RRF | 混合 + 过滤 + rerank | 混合 + 过滤 + 查询分解 + 路由 |
| Rerank | 可选本地小模型 | bge/Qwen3 reranker | 本地 reranker + 按需 LLM 精排 |
| 生成 | OpenAI 兼容 API | API + 本地模型画像 | 模型路由 + 结构化引用 + 自检 |
| 编排 | 自研 pipeline | 自研 + FastAPI | 自研 + LangGraph 深研模式 |
| 评测 | pytest + 100 题 | CI + RAGAS/DeepEval | 持续评测 + 线上反馈闭环 |
| 安全 | 本地单用户 | 基础 ACL + 审计 | 完整 ACL/租户/PII/审计 |
| 界面 | Streamlit | Streamlit / Web | Web + API |
| 规模 | <10 万块 | 10 万–100 万块 | 100 万块以上 |

**A 档是当前项目的自然延伸**；B 档是团队化的最小改动路径；C 档只在有明确多租户/大规模需求时启动。

## 16. 路线图与验收标准

> 不设时间承诺，按版本推进；每个版本的验收以评测数据为准。

### v0.2 — 可信基础

- [ ] 向量缓存 + float32 + 批量加载，检索计算 p95 在 10 万块下 <300ms（不含 embedding API）。
- [ ] 元数据列/索引：`company / ticker / doc_type / fiscal_year / report_date`，检索支持 pre-filter。
- [ ] 可选 reranker（bge-reranker-v2-m3 / Qwen3-Reranker-0.6B），失败回退 RRF。
- [ ] 100 题起步的 golden set + Recall@5 / 引用准确率 / 数值准确率基线，接入 CI。
- [ ] SSE 流式输出。
- [ ] 引用内容重叠校验 + 数值存在性校验。
- [ ] pdfplumber 表格解析 POC 报告（20 份真实文档）。
- [ ] 保持现有单测全绿，新增检索/校验单测。

### v0.5 — 团队可用

- [ ] Docling 可选 extra，并在 POC 通过后成为 PDF/DOCX 默认解析器。
- [ ] parent-child 切分 + 表格行感知，Recall@5 相对 v0.2 提升 ≥5 个点。
- [ ] BGE-M3 / Qwen3-Embedding 本地画像 + 重嵌入命令。
- [ ] LanceDB 或 Qdrant adapter，100 万块规模测试报告。
- [ ] 查询改写（multi-query；HyDE 按类型路由）。
- [ ] FastAPI 服务 + 异步入库。
- [ ] 接入 Langfuse 或 Phoenix（可选），分阶段 trace。
- [ ] 基础 ACL + 查询审计设计评审。

### v1.0 — 生产

- [ ] 文档级 ACL、租户隔离、审计日志、PII 脱敏。
- [ ] contextual retrieval（高价值文档）与查询分解。
- [ ] 模型路由 + 结构化引用 + 回答自检。
- [ ] 生产向量库（Qdrant/Milvus/pgvector）与备份/恢复演练。
- [ ] SLO：检索/生成延迟、错误率、成本；告警与容量规划。
- [ ] 注入/越权/引用伪造红队测试纳入 CI。

## 17. 决策记录与待验证清单

### 17.1 架构决策记录（ADR）

| 编号 | 决策 | 理由 | 复审触发 |
| --- | --- | --- | --- |
| ADR-001 | 核心保持自研显式 pipeline，不引入编排框架作为默认依赖 | 透明、可测、依赖少；金融场景需要可审计 | 出现多步/工具调用需求 |
| ADR-002 | SQLite 作为默认事实源，向量索引可替换 | 零运维、单文件、易备份 | 规模/并发超过单机阈值 |
| ADR-003 | 保留 BM25 + dense + RRF 混合检索 | 金融实体/数字需要精确召回，RRF 无需分数校准 | 评测显示单路更优或融合无收益 |
| ADR-004 | reranker 可选、可降级 | 质量收益需按语料验证，不能牺牲离线可用性 | 本地 reranker 稳定且延迟达标 |
| ADR-005 | 引用与数值校验是生成层必选项 | “可溯源”是产品核心承诺 | 校验误报率过高时调整阈值 |
| ADR-006 | 默认安装不引入 AGPL/GPL 组件 | 许可证合规；避免下游用户被动受限 | 法务明确许可策略 |
| ADR-007 | 暂不引入 GraphRAG / agentic RAG | 成本与复杂度高，当前问题类型未证明需要 | 多跳/关系型问题占比显著且评测有收益 |

### 17.2 POC 清单

| POC | 输入 | 成功标准 |
| --- | --- | --- |
| 解析质量 | 20 份真实财报/研报/公告（含扫描件） | 表格单元格准确率、页码映射准确率、关键数字召回率达标 |
| Embedding | 100–300 题 golden set | BGE-M3/Qwen3 vs OpenAI：Recall@5、MRR、成本/延迟 |
| Rerank | 同一批候选 | nDCG@5 提升、p95 延迟、失败回退正确 |
| 向量规模 | 10 万/50 万/100 万块 | p95 延迟、内存、构建时间、召回损失 |
| 切分消融 | 现状 vs 标题感知 vs 表格行感知 vs parent-child | 表格题/跨段题 Recall 与引用准确率 |
| 生成质量 | 固定检索结果 | 引用准确率、数值准确率、拒答正确率 |
| Judge 一致性 | 50 题人工标注 | LLM judge 与人工一致率可接受 |
| ACL/审计 | 需求评审 + 原型 | 权限模型、审计字段、保留期确认 |

## 18. 参考来源

> 模型与工具迭代很快，以下为官方入口；版本、许可证和基准数据请以仓库/模型卡最新内容为准。本文未使用未经验证的二手榜单数字。

**评测与基准**

- MTEB Leaderboard：<https://huggingface.co/spaces/mteb/leaderboard>
- C-MTEB：<https://github.com/FlagOpen/FlagEmbedding>

**Embedding / Reranker**

- BGE / FlagEmbedding：<https://github.com/FlagOpen/FlagEmbedding>
- Qwen3-Embedding：<https://huggingface.co/Qwen/Qwen3-Embedding-0.6B>
- Qwen3-Reranker：<https://huggingface.co/Qwen/Qwen3-Reranker-0.6B>
- OpenAI Embeddings：<https://platform.openai.com/docs/guides/embeddings>
- Cohere Rerank：<https://docs.cohere.com/docs/rerank>
- Voyage Embeddings：<https://docs.voyageai.com/docs/embeddings>

**文档解析**

- pypdf：<https://github.com/py-pdf/pypdf>
- pdfplumber：<https://github.com/jsvine/pdfplumber>
- Docling：<https://github.com/docling-project/docling>
- MinerU：<https://github.com/opendatalab/MinerU>
- Marker：<https://github.com/VikParuchuri/marker>
- Unstructured：<https://github.com/Unstructured-IO/unstructured>
- PaddleOCR：<https://github.com/PaddlePaddle/PaddleOCR>

**存储与检索**

- SQLite：<https://www.sqlite.org/>
- sqlite-vec：<https://github.com/asg017/sqlite-vec>
- FAISS：<https://github.com/facebookresearch/faiss>
- LanceDB：<https://github.com/lancedb/lancedb>
- Chroma：<https://github.com/chroma-core/chroma>
- Qdrant：<https://github.com/qdrant/qdrant>
- pgvector：<https://github.com/pgvector/pgvector>
- Milvus：<https://github.com/milvus-io/milvus>
- OpenSearch：<https://github.com/opensearch-project/OpenSearch>

**切分与检索增强**

- Anthropic Contextual Retrieval：<https://www.anthropic.com/news/contextual-retrieval>
- LangGraph：<https://github.com/langchain-ai/langgraph>
- LlamaIndex：<https://github.com/run-llama/llama_index>
- Haystack：<https://github.com/deepset-ai/haystack>
- DSPy：<https://github.com/stanfordnlp/dspy>

**评测与可观测**

- RAGAS：<https://github.com/explodinggradients/ragas>
- DeepEval：<https://github.com/confident-ai/deepeval>
- Arize Phoenix：<https://github.com/Arize-ai/phoenix>
- Langfuse：<https://github.com/langfuse/langfuse>
- promptfoo：<https://github.com/promptfoo/promptfoo>

**平台型产品**

- RAGFlow：<https://github.com/infiniflow/ragflow>
- Dify：<https://github.com/langgenius/dify>
