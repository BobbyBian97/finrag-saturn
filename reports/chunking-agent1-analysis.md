# 金融文档切分（Chunking）主流规则与 FinRAG-Saturn 差距分析

> 角色：Agent1（行业分析师 + 代码分析师）  
> 阶段：分析（未修改任何源码/测试/配置/README，未执行任何 git 写操作）  
> 日期：2026-11-16  
> 代码基线：`feature/admin-dev` 工作区（含未提交改动）  
> 质量基线：193 个 pytest 全过、`ruff check src` 0 告警  
> 唯一产物：本文件

---

## 0. 结论摘要

1. **当前实现是"可用的基线"，但不是金融业主流。** `FixedWindowChunker` 采用 800 字符固定窗口 + 120 字符重叠 + 窗口尾部 40% 句读回退 + 表格整块保留，属于 2023 年前后的通用 RAG 基线；2024–2026 年金融 RAG 的主流已转向"版面/结构优先 → token 预算 → 表格专项 → 上下文增强 → 混合索引"。
2. **最高风险不是"切得不够语义"，而是"切完后放不进 embedding 模型"。** 表格块完全不设上限（`chunkers.py:58`），实测测试语料中一份 CSV 被解析为 **82,542 字符的单个表格块**；OpenAI `text-embedding-3-small` 上限 8,191 token，常见中文模型 `bge-large-zh-v1.5` 上限 512 token，二者都会被超限（报错或静默截断）。
3. **结构信息在解析阶段大量丢失。** 实测 3 份年报 PDF（250/181/389 页）分别切成 434/373/927 个 chunk，**section 覆盖率为 0%**；实测监管规则 DOCX（492 段）因标题全部是 `Normal/Normal (Web)/toc` 样式，被解析为 **1 个 block、section=None、31 个 chunk**。这直接削弱引用溯源与检索精度。
4. **一期不需要新依赖、语义切分或版面引擎。** 最高性价比的五项规则化改造是：①表格行组化 + 表头重复 + 上限守卫；②把标题/章节/页码/表格表头以确定性前缀注入 embedding、BM25 与生成提示；③标题/条款正则识别与 section path；④字符→token 预算守卫（含合并块不得超 target）；⑤接入前校验与 anchor 元数据扩展（不改 SQLite 表结构）。
5. **SemanticChunker、RAPTOR、GraphRAG、Late Chunking、LLM Contextual Retrieval 一期均不建议实装。** 现状的瓶颈是结构、表格与 token 预算；这些"高级方案"成本高、评测证据混合，且会绕开更基础的工程问题。

---

## 1. 分析范围、方法与证据口径

### 1.1 代码核查清单

| 模块 | 关键文件 | 核查内容 |
| --- | --- | --- |
| 切片核心 | `src/finrag_saturn/core/ingest/chunkers.py` | 窗口、边界、重叠、表格、碎片合并、anchor |
| 策略与配置 | `src/finrag_saturn/types.py`、`src/finrag_saturn/config.py`、`src/finrag_saturn/bootstrap.py` | `ChunkPolicy` 字段、环境变量注入、装配 |
| 解析器 | `src/finrag_saturn/adapters/parsers/*.py`、`common.py` | 各格式 block 粒度、page/section/is_table、表格序列化 |
| 索引/存储 | `src/finrag_saturn/adapters/stores/hybrid_index.py`、`sqlite_store.py`、`vector_numpy.py` | 文本如何进入 embedding/BM25、chunks 表结构 |
| 接入编排 | `src/finrag_saturn/services/ingest_service.py` | 状态机、重入 version、旧切片替换顺序 |
| 生成/引用 | `src/finrag_saturn/core/generation/prompts.py`、`citations.py`、`refusal.py` | prompt 中的资料形态、引用字段来源 |
| 检索 | `src/finrag_saturn/core/retrieval/bm25.py`、`hybrid.py`、`rerank.py` | 中文 BM25 分词、混合召回与重排 |
| 测试 | `tests/test_protocols.py`、`tests/test_ingest.py`、`tests/test_retrieval.py` | 既有切片行为覆盖 |

### 1.2 动态实测（只读，项目 `.venv`）

在项目虚拟环境中直接调用现有 Loader + 默认 `FixedWindowChunker`，对 `D:\workspace\AI-RAGFinance\docs\测试资料\` 的公开金融语料做只读测量，未写数据库、未调用外部 embedding：

| 样本 | 实测结果 | 说明 |
| --- | --- | --- |
| `三一重工2025年年度报告.pdf` | 250 页；页均 930 字符、页最大 2,506；434 chunks；section 覆盖 0 | PDF 每页一个 block，无章节 |
| `东方财富2025年年度报告.pdf` | 181 页；页均 1,156、页最大 2,656；373 chunks；section 覆盖 0 | 同上 |
| `中信证券2025年年度报告.pdf` | 389 页；页均 1,397、页最大 6,576；927 chunks；section 覆盖 0 | 单页最大 6,576 字符，仍按 800 硬窗口切 |
| `上海证券交易所交易规则（征求意见稿）.docx` | 492 段、0 表格；样式全部为 `Normal`/`Normal (Web)`/`toc 1/2`；1 block、19,854 字符、31 chunks、section=None | 仅识别 `Heading/标题` 样式，真实监管文档标题全部漏检 |
| `关于就《上海证券交易所上市公司证券发行上市审核规则（征求意见稿）》公开征求意见的通知-附件1.docx` | 1 block、10,978 字符、17 chunks、section=None | 同上 |
| `中金所日行情20261110_1_utf8.csv` | 单文件 82,542 字符 → **1 个表格 chunk** | 整表直投 embedding，必超限 |
| `贵州茅台2025年日行情.csv` | 16,523 字符 → 1 个表格 chunk | 同上，超 512-token 模型 |
| `国家统计局-2026年10月CPI数据表.xlsx` | 1,246 字符 → 1 个表格 chunk | 本样本小，但生产导出可能极大 |
| `Apple-10-K-2026-full-submission.txt` | 10,902,198 字符；chunk 耗时 0.45s；**17,194 chunks** | EDGAR 全文含 SGML/XBRL 头，全量进入索引 |
| 测试语料整体 | 100 份：PDF 62、DOCX 6、HTML 13、HTM 8、CSV 8、XLSX 2、TXT 1 | 与 `docs/测试资料/README.md` 一致 |

> 测量方法说明：仅统计字符数、块数、section 是否为空、chunk 数；未做 embedding 调用，因此"超限"结论依据模型公开 token 上限与字符量保守估算，需在接入环境用真实 embedding 端点做一次 400 错误验证。

### 1.3 外部资料口径

- 检索日期：2026-11-16。
- 代码事实全部有 `file:line` 引用；外部结论给出来源链接，关键数字尽量引用论文/官方文档口径。
- 本环境对部分站点的直接抓取受限，报告中的外部链接按论文/官方文档规范列出；无法逐页复核的数字已避免给出精确值，或标注"论文报告"。

---

## 2. 2024–2026 金融 RAG 主流切分方案

### 2.1 粒度与上下文增强的四条主线

#### （1）Anthropic Contextual Retrieval（2024-09）

- **做法**：在切分后，用 LLM 为每个 chunk 生成一段 50–100 token 的"该 chunk 在原文中的位置/主题"说明，前置到 chunk 文本后再做 embedding 与 BM25。
- **效果**：论文/官方口径称，Contextual Embeddings 将检索失败率降低约 **49%**；叠加 Contextual BM25 后降低约 **67%**；再叠加 rerank 继续改善。
- **成本**：需要为每个 chunk 调用 LLM，官方以 prompt caching 把成本压到约 **每百万文档 token 1 美元量级**（随模型/缓存命中变化）。
- **启示**：金融文档的 chunk 大量出现"本公司/该指标/上述条款"等指代，**上下文注入是最高杠杆的改造之一**；但一期可用"确定性元数据前缀"低成本近似，无需全量 LLM。
- 来源：[Anthropic: Introducing Contextual Retrieval](https://www.anthropic.com/news/contextual-retrieval)、[官方文档](https://docs.anthropic.com/en/docs/build-with-claude/contextual-retrieval)

#### （2）Dense X Retrieval / Proposition Chunking（EMNLP 2024）

- **做法**：把 passage 分解为"原子事实命题"（proposition）再索引，而不是按段落/句子索引。
- **效果**：论文报告 proposition 级检索在开放域 QA 上优于 passage 级，检索召回有约 **12%** 量级的提升；证据更短、更聚焦。
- **代价**：需要 LLM 生成命题，索引条目数显著增加，命题噪声/幻觉会影响检索。
- **启示**：金融表格与年报段落适合"一行一事实"的行级事实化，但**一期不应上 LLM 命题生成**；可先用规则化"行事实"（表头 + 行标签 + 数值 + 单位）近似。
- 来源：[Dense X Retrieval: What Retrieval Granularity Should We Use? (arXiv:2312.06648)](https://arxiv.org/abs/2312.06648)

#### （3）Late Chunking（Jina AI, 2024-09）

- **做法**：先用长上下文 embedding 模型对整篇文档做一次前向，得到 token 级向量；再按 chunk 的 token 区间做 mean pooling，得到"带全文上下文的 chunk 向量"。
- **前提**：embedding 模型上下文足够长（如 8K token 级），且需要 token 边界与 chunk 边界对齐。
- **优点**：不增加 LLM 调用；对指代消解、跨段主题保持有效。
- **一期不适用**：当前 provider 以 OpenAI 兼容 `/embeddings` 单条文本为输入，未暴露 token 级向量；且整篇年报远超模型上下文，需换模型与重建索引。
- 来源：[Late Chunking (arXiv:2409.04701)](https://arxiv.org/abs/2409.04701)、[Jina AI 博客](https://jina.ai/news/late-chunking-in-long-context-embedding-models/)

#### （4）RAPTOR（ICLR 2024）

- **做法**：chunk → embed → UMAP/GMM 聚类 → LLM 摘要 → 递归形成"摘要树"；检索时可用树遍历或 collapsed-tree 全节点检索。
- **效果**：论文报告在 QuALITY 等长文档 QA 上使用 GPT-4 有约 **20 个绝对点**的提升。
- **代价**：需要大量 LLM 摘要调用、聚类依赖、额外树结构存储；金融表格/数值并不因摘要而保真。
- **启示**：适合"长文档主题型/多跳问答"的二期能力，不是一期切分缺陷的解药。
- 来源：[RAPTOR (arXiv:2401.18059)](https://arxiv.org/abs/2401.18059)、[参考实现](https://github.com/parthsarthi03/raptor)

#### （5）语义切分到底值不值得

- Chroma 2024 的系统评测发现：**recursive character / token-based 切分是强基线**，语义切分（embedding 相似度断点）并不稳定优于简单方法；LLM-based 切分更贵且收益不稳定。
- 2024 年的"语义切分计算成本"研究也给出类似结论：语义切分在部分长文本上有收益，但计算开销大、chunk 尺寸不稳定，不能作为默认方案。
- **结论**：先把"结构 + 表格 + token 预算 + 元数据"做好，再考虑语义切分；一期不实装 `SemanticChunker` 是合理的。
- 来源：[Chroma: Evaluating Chunking Strategies for Retrieval](https://research.trychroma.com/evaluating-chunking)、[Is Semantic Chunking Worth the Computational Cost? (arXiv:2410.13070)](https://arxiv.org/abs/2410.13070)、[Pinecone: Chunking Strategies](https://www.pinecone.io/learn/chunking-strategies/)

### 2.2 工具链现状与对切分的启示

| 工具/方案 | 核心能力 | 对金融切分的启示 | 一期可用性 |
| --- | --- | --- | --- |
| LlamaIndex | `SentenceSplitter`、`SentenceWindowNodeParser`、`HierarchicalNodeParser`（父子）、`SemanticSplitterNodeParser`、Markdown/HTML 解析器 | 父子块/句窗是主流；检索小块、生成大块 | 概念可用，依赖不引入；用现有 seq/section 实现近似 |
| LangChain | `RecursiveCharacterTextSplitter`（默认 1000 字符/200 重叠）、Markdown/HTML header splitter、`ParentDocumentRetriever` | 递归分隔符优先段落/句子；中文可自定义 `。！？；` 分隔符 | 规则可借鉴；不新增依赖即可自研 |
| Unstructured | 元素化解析（Title/NarrativeText/Table/ListItem）、`chunk_by_title` | 按标题分块、表格作为独立元素、保留章节 | 解析能力可借鉴；依赖重，一期不引入 |
| Docling（IBM） | 版面分析、阅读顺序、TableFormer 表格结构、Markdown/JSON 导出、`HybridChunker`（token-aware + 标题层级） | 金融 PDF 的版面/表格正解方向；HybridChunker 是"结构 + token"融合代表 | 二期评估；一期不引入 |
| MinerU（上海 AI Lab） | PDF 版面、公式、表格识别，中文文档友好，Markdown/JSON 输出 | 年报/研报/扫描件的中文版面解析候选 | 二期评估；一期不引入 |
| RAGFlow | DeepDoc 版面/OCR/表格结构识别 + 模板化 chunk | 国内企业 RAG 常见"模板 + 版面"路线 | 二期评估；一期只借鉴模板思想 |
| pypdf | 逐页文本抽取，无版面/表格/阅读顺序 | 当前实现的来源；适合纯文本层 PDF 的兜底 | 已用；不作为结构来源 |

来源：[LlamaIndex Node Parsers](https://docs.llamaindex.ai/en/stable/module_guides/loading/node_parsers/modules/)、[LangChain RecursiveCharacterTextSplitter](https://python.langchain.com/docs/how_to/recursive_text_splitter/)、[Unstructured Chunking](https://docs.unstructured.io/open-source/core-functionality/chunking)、[Docling (arXiv:2408.09869)](https://arxiv.org/abs/2408.09869)、[Docling 仓库](https://github.com/docling-project/docling)、[MinerU (arXiv:2409.18839)](https://arxiv.org/abs/2409.18839)、[MinerU 仓库](https://github.com/opendatalab/MinerU)、[RAGFlow](https://github.com/infiniflow/ragflow)

### 2.3 金融基准对切分的硬约束

| 基准 | 规模/对象 | 对切分的启示 |
| --- | --- | --- |
| FinanceBench | 10,231 个开放问题、368 份 SEC 文件（10-K/10-Q/8-K 等）；论文报告最强 GPT-4 检索基线约 19% 准确率 | 金融问答的瓶颈常在检索与表格理解，不只是生成；chunk 必须保住表格与上下文 |
| FinQA | 8,281 个 QA、2,789 份财报（S&P 500 earnings reports） | 多步数值推理要求"表格行 + 表头 + 单位"同时可见，不能把表格切成碎片 |
| TAT-QA | 16,552 个问题、2,757 个 hybrid contexts（表格 + 文本） | 表格与叙述混排是常态；切分需保留表格与相邻解释文本 |

来源：[FinanceBench (arXiv:2311.11944)](https://arxiv.org/abs/2311.11944)、[FinQA (arXiv:2109.00122)](https://arxiv.org/abs/2109.00122)、[TAT-QA (arXiv:2105.07624)](https://arxiv.org/abs/2105.07624)

### 2.4 中文 embedding 的 token 上限（决定 chunk 尺寸）

| 模型 | 最大输入 token | 维度/备注 | 对 800 字符中文 chunk 的含义 |
| --- | --- | --- | --- |
| `bge-large-zh-v1.5` | **512** | 1024 维；中文 BERT 类 tokenizer，中文约 1 字≈1 token | 800 字大概率超限，尾部被截断；表格更严重 |
| `bge-m3` | **8,192** | 1024 维；dense/sparse/multi-vector；100+ 语言 | 800 字可容纳，但长表格仍可能超 |
| `text-embedding-3-small` | **8,191** | 默认 1536 维，可降维 | 当前 `.env` 使用；普通 chunk 安全，82K 字符表格不安全 |
| `text-embedding-3-large` | **8,191** | 默认 3072 维，可降维 | 同上 |
| `Qwen3-Embedding`（2025） | **32,768** | 0.6B/4B/8B；长上下文 | 具备 Late Chunking 类方案的模型基础，但一期不引入 |

来源：[BAAI/bge-large-zh-v1.5 模型卡](https://huggingface.co/BAAI/bge-large-zh-v1.5)、[BGE-M3 (arXiv:2402.03216)](https://arxiv.org/abs/2402.03216)、[OpenAI Embeddings 指南](https://platform.openai.com/docs/guides/embeddings)、[Qwen3-Embedding (arXiv:2506.05176)](https://arxiv.org/abs/2506.05176)

> 工程含义：**chunk 的尺寸必须以部署模型的 token 上限为准，而不是全局写死 800 字符。** 当前 `.env` 的 `text-embedding-3-small` 对叙述块尚可，但一旦切到私有化 `bge-large-zh-v1.5`（金融内网常见），默认 800 字符会系统性截断。

### 2.5 其他相关但不作为一期主线的方案

- **GraphRAG**：实体/关系图 + 社区摘要，适合跨文档关系型问题，但构建成本高、对表格数值不友好，一期不做。来源：[GraphRAG (arXiv:2404.16130)](https://arxiv.org/abs/2404.16130)
- **Lost in the Middle**：长上下文中间位置的信息利用率下降；提示应按相关度排序并控制上下文长度，支撑"小块检索 + 预算裁剪"。来源：[Lost in the Middle (arXiv:2307.03172)](https://arxiv.org/abs/2307.03172)
- **金融报告分块预印本**：2025 年工业界预印本《Financial Report Chunking for Effective Retrieval Augmented Generation》强调"元素/结构感知切分优于固定 token 切分、表格与元数据需保留"，与本报告结论一致。来源：[arXiv 标题检索](https://arxiv.org/search/?query=Financial+Report+Chunking+for+Effective+Retrieval+Augmented+Generation&searchtype=all)

---

## 3. 金融文档类型与刚性约束

| 文档类型 | 典型结构 | 典型问法 | 切分刚性约束 | 测试语料实例 |
| --- | --- | --- | --- | --- |
| 监管法规/制度/交易所规则 | 章-节-条-款-项；文号、发布日期、生效日期；目录 | "第 X 条规定了什么""现行有效版本是哪版" | **条款原子性**：不得把一条切成两半；章节路径与条号必须可引用；时效元数据 | 25 份央行/国务院/上交所 HTML/DOCX/PDF |
| 年报/招股书/募集说明书 | 数百页；第一节/第二节…；MD&A、财务报表、附注；大量表格 | "2025 年营业收入及同比""募集资金用途" | 页码 + 章节路径；表格不可按字符硬切；跨页表格需合并/表头重复 | 15 份年报 + 6 份招股书 PDF |
| 卖方研报 | 10–30 页；投资要点、盈利预测、估值表；页眉页脚 | "目标价/评级/盈利预测是多少" | 短文档也要分节；预测表整表或行组保留；作者/日期/标的元数据 | 27 份券商研报 PDF |
| 合同/协议 | 第 X 条、甲乙方、金额、期限、违约、争议解决 | "违约金比例""管辖法院" | 条款级切分；金额/期限/主体不跨块；合同版本与生效日期 | 生产场景为主，测试语料未单列 |
| 财报 Excel/CSV | sheet、表头、单位行、日期/科目/数值列 | "某日收盘价""某月 CPI 同比" | 行组切分 + 表头重复 + 单位保留；数值不得错位/截断；sheet/行范围可定位 | 8 CSV + 2 XLSX（含 82K 字符 CSV） |
| 公告/舆情 | 短 HTML；标题、公告编号、日期、正文、表格 | "某公告的分红方案" | 标题/日期/编号元数据；按段落切；表格独立；来源 URL | 13 HTML + 8 HTM + 8 PDF 公告 |
| FAQ/客服知识 | 一问一答或短条目 | "某业务办理条件" | 一问一答为一个 chunk；问题与答案不得分离；意图标签 | 生产场景为主 |
| 会议纪要/访谈 | 议题、发言人、时间戳、决议/待办 | "谁在何时决定了什么" | 按议题/发言段切；保留说话人与时间；决议/行动项单独成块 | 生产场景为主 |

**跨类型刚性约束：**

1. **引用可定位**：金融答案必须能回到"文档 + 页/章节/条款/表格行"；切分时不能丢掉定位字段。
2. **数值完整性**：金额、百分比、日期、股份数、利率不得被切断、四舍五入或跨块丢单位。
3. **时效与版本**：法规/合同/公告有生效、失效、修订版本；检索与生成需能感知。
4. **权限与分级**：切片继承文档的 `corpus_id/data_level`；切分不得绕过权限前置过滤。
5. **结构优先于语义**：金融文档的结构（章/节/条/表）比"embedding 相似度断点"更可靠、更便宜、更可审计。

---

## 4. 主流切分规则分层体系（L0–L5）

> 设计原则：逐层降级。能拿到版面就用版面；拿不到版面用结构；结构也没有才用长度/语义兜底；表格单独走专项；最后做上下文增强与索引组织。不是每份文档都要走满六层。

| 层 | 名称 | 适用条件 | 规则与参数区间 | 代表工具/论文 | 金融注意点 | 一期取舍 |
| --- | --- | --- | --- | --- | --- | --- |
| L0 | 版面解析 | PDF/扫描件/复杂版式；表格跨页/多栏 | 阅读顺序、页/bbox、表格结构、OCR（按需）；输出元素树 | Docling、MinerU、Unstructured、pdfplumber/PyMuPDF | 年报/招股书多栏、页眉页脚、跨页表；表格列错位会直接污染数值 | **不做**（无新依赖、语料有文本层）；二期评估 |
| L1 | 结构感知 | 有章节/条款/标题/工作表/HTML 标题 | 按章-节-条-款-项；section path 深度≤3、长度≤120 字符；小节超过 1–3K token 再切 | Unstructured `chunk_by_title`、Docling `HybridChunker`、LlamaIndex Hierarchical/Markdown parser、RAGFlow 模板 | 条款原子性；年报标准节名；法规条号；目录行需排除 | **P0**：正则 + DOCX/HTML/PDF 标题识别 |
| L2 | 语义与长度兜底 | 无结构长文本；章节内部过长 | 递归分隔符：空行→换行→中文句读→分号/逗号→字符；size 256–512 token 默认，长叙述 512–1024；overlap 10–20%；min 50–150 token | LangChain RecursiveCharacterTextSplitter、Chroma 评测、语义切分研究 | 金额/日期/编号不可切断；句读集合要含全角；英文缩写句点要防误切 | **P0**：保留现有窗口 + token 守卫 + 数字保护 |
| L3 | 表格/数值专项 | CSV/XLSX/HTML 表/DOCX 表/PDF 表 | 小表整块；大表按行组 10–40 行或 ≤512 token/1–2K 字符；每块重复表头 + 单位行；行标签随行 | Docling TableFormer、Unstructured Table、MinerU、RAGFlow TSR | 表头/单位/合并单元格/脚注；数值不得跨块；行级事实可检索 | **P0**：行组切分 + 表头重复 + 上限 |
| L4 | 上下文增强 | 所有 chunk；尤其指代多、跨章节问答 | 元数据前缀 ≤100 token；父子块（child 200–400 token，parent 1.5–3K token）；Contextual Retrieval（LLM 50–100 token）；Late Chunking | Anthropic Contextual Retrieval、LlamaIndex Sentence Window/Parent、Late Chunking | 注入标题/章节/页码/文号/生效日期/表格单位；不要只存元数据不注入文本 | **P0 确定性前缀**；父子块 P1；LLM/Late P2 |
| L5 | 索引组织 | 多文档、主题型、多跳问答 | BM25 + dense + RRF + rerank；元数据过滤（时效/类型/权限）；RAPTOR 摘要树；GraphRAG 实体图 | 现有 HybridIndex/RRF、RAPTOR、GraphRAG | 精确术语/数字靠 BM25；叙述靠向量；重排提升 top-k；时效过滤是合规刚需 | **保留现有混合检索**；RAPTOR/GraphRAG P2 |

### 4.1 各层的落地要点

- **L0 版面解析**：金融 PDF 的表格往往跨页、列宽不固定；纯文本抽取会把列顺序打乱。一期不做引擎，但必须**承认 PDF 表格不可靠**，不要用启发式假装已解析。
- **L1 结构感知**：结构是金融文档最便宜、最可审计的信号。中文法规用"第 X 章/节/条"；年报用标准节名 allowlist；研报用"投资要点/盈利预测/风险提示"；HTML 用 `h1–h6`；Excel 用 sheet 名；DOCX 用标题样式 + 加粗短行回退。
- **L2 语义与长度兜底**：固定窗口不是原罪，关键是**在 token 预算内、在数字/条款边界上切**。语义切分只作为长叙述的可选增强，不作为默认。
- **L3 表格/数值专项**：金融表格的"最小语义单元"是**行（含表头与单位）**，不是字符。行组切分与表头重复是投入产出比最高的表格改造。
- **L4 上下文增强**：确定性前缀是"穷人版 Contextual Retrieval"；它不增加 LLM 成本，却能让 embedding/BM25/生成同时看到"这段来自哪份文档哪一节哪张表"。
- **L5 索引组织**：现有 BM25（中文双字切分、数值完整词元）+ 向量 + RRF + rerank 已是合理基线；一期不做 RAPTOR/GraphRAG，优先把 chunk 质量与元数据做好。

---

## 5. 按文档类型的切分配方表

| 文档类型 | 最小切分单元 | 典型尺寸 | 关键规则 | 必备元数据 |
| --- | --- | --- | --- | --- |
| 监管法规/制度 | **条**（条过长再按款/项） | 单条 100–800 字；超过 800 字按款切 | 条款正则识别；不得跨条合并；目录行排除；章节路径；新旧版本分库/分版本 | 文档标题、文号、章/节/条号、发布机关、发布日期、生效/失效日期、页码 |
| 年报/招股书/募集说明书 | 小节/段落；表格按行组 | 叙述 500–800 字；表格 ≤1–2K 字符或 ≤512 token | 标准节名 allowlist；页眉页脚去除；跨页表合并/表头重复；MD&A 与报表附注分开 | 文档标题、报告期、章节路径、页码、表格名/单位、币种 |
| 卖方研报 | 段落/小节；预测表行组 | 300–600 字；表格 ≤1–2K 字符 | 投资要点、盈利预测、估值表分别成块；表格保留评级/目标价/单位 | 机构、分析师、发布日期、标的/代码、评级、目标价、页码 |
| 合同/协议 | **条款** | 200–800 字/条 | 条款正则；金额/期限/主体不跨块；附件表格独立；版本号 | 合同名称、甲乙方、签署日期、生效/终止日期、条款号、页码 |
| 财报 Excel/CSV | **行组（含表头）** | 10–40 行或 ≤1–2K 字符 | 表头 + 单位行重复；按行边界切；日期/科目/数值列保持；空行/汇总行标记 | sheet 名、表头、单位、行范围、数据日期、来源文件、页码（无则空） |
| 公告/舆情 | 段落/公告 | 200–600 字 | 标题/公告编号/日期独立；正文按段；表格独立；来源 URL 去重 | 标题、公告编号、发布日期、来源 URL、证券代码、公告类型 |
| FAQ/客服知识 | **一问一答** | 100–500 字/对 | 问题与答案不分离；相似问法可同块；答案中的表格独立 | 问题、意图/标签、产品/业务、生效日期、来源 |
| 会议纪要/访谈 | 议题/发言段 | 300–800 字 | 按议题聚合；保留说话人与时间；决议/待办单独成块 | 会议名称、日期、参会人、议题、说话人、时间戳 |

---

## 6. 参数主流区间与工程经验

### 6.1 字符 vs token：必须以部署模型为准

**主流做法**：切分器内部按 token 计量，字符只作为无 tokenizer 时的降级估算。典型 tokenizer 获取方式：目标 embedding 模型自带 tokenizer、`tiktoken`（OpenAI 模型）、或服务端返回的 token 计数。

**本期约束**：不新增依赖（`pyproject.toml:13-19` 无 tokenizer/tiktoken/transformers），因此一期采用**保守字符估算 + 安全系数**：

```text
effective_chars = min(policy.size, floor(max_tokens × chars_per_token × safety))
# 中文（BGE 类）：chars_per_token ≈ 1.0；safety = 0.80–0.85 → 512 token 模型约 410–435 字符
# 英文/混合（cl100k 类）：chars_per_token ≈ 1.5–2.0；safety = 0.80
# 无把握时按 1.0 字符/token 保守处理，宁可小块
```

**模型与推荐上限（保守）：**

| 部署模型 | 最大 token | 叙述块建议 | 表格块建议 |
| --- | --- | --- | --- |
| `bge-large-zh-v1.5` | 512 | 300–400 中文字符 | ≤300–400 字符/块，10–20 行 |
| `bge-m3` | 8,192 | 600–1,000 字符 | ≤1,500–2,000 字符/块，20–40 行 |
| `text-embedding-3-small/large` | 8,191 | 600–1,000 字符 | ≤1,500–2,000 字符/块，20–40 行 |
| 长上下文模型（Qwen3-Embedding 等） | 32K | 仍建议 512–1,024 token 检索粒度 | 表格仍按行组，不因模型长而无限放大 |

> 关键：**模型上限 ≠ 最佳检索粒度**。即使模型支持 8K/32K，检索块仍建议 256–1,024 token；过大导致语义稀释、命中不精确、prompt 成本上升。

### 6.2 size / overlap / min 的区间

| 参数 | 主流区间 | 当前实现 | 评价与建议 |
| --- | --- | --- | --- |
| size | 256–512 token（默认）；长叙述 512–1,024 | 800 字符（`types.py:31`） | 对 `text-embedding-3-small` 可用；对 512-token 中文模型超限；建议改为"token 预算 + 字符降级" |
| overlap | 10–20%（50–150 token） | 120 字符（15%） | 比例合理；但需在数字/条款边界保护后重新计算 |
| min | 50–150 token 或 100–200 字符 | 50 字符（`types.py:34`） | 偏低；依赖合并兜底，但合并上限 2×size 又会制造超长块 |
| max（硬上限） | 不超过模型上限的 80–85% | 无 | **新增硬上限**：任何 chunk 不得超过 `effective_chars` |
| 合并上限 | ≤ target size，且同 section | ≤2×size、仅同 page（`chunkers.py:67`） | 风险：跨 section 合并、1600 字符超长块；改为同 section 且 ≤target |

### 6.3 表格专项参数

| 项目 | 建议 |
| --- | --- |
| 小表 | 整表保留（若 ≤ 表格上限） |
| 大表 | 按行组切分，10–40 行/块；每块重复表头（首行）与单位行（如"单位：万元"） |
| 行内换行 | 以结构化 `rows` 为准，不用文本行数猜；CSV 引号内换行需按 csv reader 处理 |
| 合并单元格 | 记录左上角值与跨行/跨列范围；至少把行标签带入每行 |
| 数值 | 不切金额/百分比/日期；数值词元多重集在切分前后应一致 |
| 表头识别 | 前 1–3 行候选：首行 + 单位行；若首行像标题，重复首行 + 下一行 |
| 表格摘要 | 可选：表名 + 维度 + 单位 + 行标签；用于 embedding/BM25 增强 |
| 上限 | 表格上限与叙述 target **分开配置**：8K 模型 ≤1,500–2,000 字符（table_max_tokens 可设 1,500）；512 token 模型 ≤300–400 字符（table_max_tokens ≈400）；两者都必须 ≤ 模型上限 ×0.8；单行超限时按单元格切并重复行标签 |

### 6.4 中文断句与标号正则（可直接用于实现）

```python
import re

# 句子边界：中文/英文句读；注意 Python 定宽 lookbehind 合法
SENTENCE_BOUNDARY = re.compile(r"(?<=[。！？；!?;])\s*|\n+")

# 中文标题/编号（强规则）
HEADING_ZH = re.compile(
    r"^\s*(?:"
    r"第[零一二三四五六七八九十百千万0-9]+[章节篇部分]"
    r"|[一二三四五六七八九十]+、"
    r"|[（(][一二三四五六七八九十0-9]+[）)]"
    r")"
)

# 条款
ARTICLE_ZH = re.compile(
    r"^\s*第[零一二三四五六七八九十百千万0-9]+条(?:之[零一二三四五六七八九十]+)?"
)

# 阿拉伯编号：1. / 1.2 / (1) / 1、
NUMBERED_ZH = re.compile(r"^\s*(?:\d+(?:\.\d+){0,3}[、.．\s]|[（(]\d+[）)])")

# Markdown 标题
MARKDOWN_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")

# 英文年报 Part/Item（SEC 10-K/10-Q）
EN_ITEM = re.compile(r"^\s*(?:PART|ITEM)\s+[IVXLC0-9]+", re.IGNORECASE)
```

**工程经验与坑：**

- 目录行必须排除：`toc 1/2` 样式、行尾带页码（如 `第一章 总则\t6`）、`……` 引导线、连续短行；否则目录会被误判为章节。
- 年报标准节名 allowlist（"第一节 释义、第二节 公司简介和主要财务指标、第三节 管理层讨论与分析、第四节 公司治理、第五节 环境与社会责任、第六节 重要事项、第七节 股份变动及股东情况、第八节 优先股、第九节 债券、第十节 财务报告"）比宽松正则精度高。
- 标题判定加约束：长度 ≤40 字符、不以 `。；，` 结尾、不含多个数字/单位、不要是纯日期/纯数值行。
- 中文数字与阿拉伯数字都覆盖；全角括号/句号/百分号；英文缩写 `U.S.`、`No.` 的句点不应切断（可用数字/缩写保护）。
- 条款正则命中后，**条号必须写入元数据**，不能只当作普通文本。

### 6.5 数值完整性校验（可自动化）

对每个表格/数值密集块做以下断言：

1. **数值多重集不变**：切分前后 `re.findall(NUMERIC_TOKEN, text)` 的多重集完全一致（允许排序）。
2. **单位跟随**：每个数值块包含单位行或表头中的单位（元/万元/亿元/%/股/倍）。
3. **行标签跟随**：每个行组块的首列标签与数值在同一块。
4. **日期不切**：`20xx年xx月xx日`、`20xx-xx-xx` 不跨块。
5. **列数一致**：同一表格块内每行 `|` 分隔的列数一致（或记录合并单元格例外）。
6. **数值不重写**：不做格式化/四舍五入；保留原文符号、千分位、括号负数。

### 6.6 引用定位字段：现状 vs 目标

| 字段 | 当前 | 目标 | 用途 |
| --- | --- | --- | --- |
| `doc_id` | 有 | 保持 | 文档定位 |
| `title` | `anchor.title`（`chunkers.py:80`） | 保持，并进入 prompt/embedding 前缀 | 引用卡片/检索上下文 |
| `page` | PDF 有；DOCX/CSV/XLSX/HTML/TXT 无 | PDF 页码；其他格式为空或逻辑页 | 引用定位 |
| `section` | DOCX 最后一个标题；PDF/HTML/TXT 为空 | **section path**（章 > 节 > 条），leaf 保留在 `section`，完整路径放 `anchor.section_path` | 引用/上下文 |
| `sheet` | 仅 XLSX 的 `section` | `anchor.sheet` | Excel 定位 |
| `row_start/row_end` | 无 | `anchor.row_start/row_end` | 表格行级引用 |
| `table_header/unit` | 无 | `anchor.table_header/table_unit` | 数值语义/表头重复 |
| `char_start/char_end` | 无 | `anchor.char_start/char_end`（块内偏移） | 高亮/回链（F-13） |
| `effective_date/expiry_date` | `Document` 有（`types.py:50-51`），chunk 无 | `anchor.effective_date/expiry_date` | 法规时效过滤/提示 |
| `document_version` | `Document.version` 有 | `anchor.document_version` | 版本引用 |
| `strategy_version` | 无 | `anchor.strategy_version` | 切分策略升级/重索引追踪 |

> 约束：**不新增 SQLite 列**；以上全部放入现有 `anchor` JSON（`chunkers.py:79-83`、`sqlite_store.py:68-80`）。

### 6.7 生成端上下文预算

- `config.py:118` 定义了 `max_context_chars=8000`，但全仓库未使用（grep 仅命中 config）。这意味着 prompt 资料长度没有硬约束。
- 主流做法：按融合分数排序，累计字符/token 到预算；同一文档相邻重叠块去重；保留引用编号与 Citation 对齐；表格块超预算时优先保留表头 + 命中行。
- 一期建议：在生成前对 `hits` 做预算裁剪与去重，保证 `len(material) ≤ max_context_chars`，并记录被裁剪的命中数量用于审计/调试。

---

## 7. 差距分析：当前实现 vs 金融业主流

### 7.1 逐维度对比

| # | 维度 | 当前实现（file:line） | 金融业主流 | 差距与具体风险 |
| --- | --- | --- | --- | --- |
| 1 | 计量单位 | `ChunkPolicy.size` 为字符；`_split_text` 用 `len(text)`（`chunkers.py:11-15`）；无 tokenizer 依赖（`pyproject.toml:13-19`） | 以部署模型 token 上限为准，字符仅降级 | 800 字符对 512-token 中文模型超限；切点与模型能力脱节 |
| 2 | 超长表格 | 表格整块不切（`chunkers.py:58`）；CSV 整文件一表（`csv.py:28-33`）；XLSX 每 sheet 一表（`excel.py:31-35`） | 行组切分、表头重复、块级 token 上限 | 实测 82,542 字符单块；OpenAI 8,191 token / BGE 512 token 必超；接入报错或静默截断 |
| 3 | PDF 结构 | 每页一个 block，无标题/表格标记（`pdf.py:21-29`） | 版面 + 阅读顺序 + 章节/表格 | 年报实测 373–927 chunks，section 覆盖率 0%；表格被当正文窗口切 |
| 4 | DOCX 标题 | 仅识别 `Heading`/`标题` 样式（`docx.py:13-15`） | 样式 + 编号/加粗/短行回退 + section path | 实测监管规则 492 段全 `Normal`，1 block、section=None；章节完全丢失 |
| 5 | DOCX 表格顺序 | 所有表格追加到文末，`section` 取最后一个标题（`docx.py:47-50`） | 表格在阅读顺序中，带位置/表头元数据 | 表格上下文错配；表格无页码；引用无法定位 |
| 6 | HTML 结构 | 忽略 `h1–h6`；正文/表格两类 block，无 section（`html.py:28-34`、`html.py:36-65`） | 标题层级 + 元素树 | 公告/政策页 section 为空，引用只能到文档级 |
| 7 | 表格语义 | `" \| "` 行文本（`common.py:38-45`）；无表头/单位/合并单元格 | Markdown/HTML 表格 + 表头/单位/脚注 | 列语义弱、单位丢失、合并单元格错位；数值问答易错 |
| 8 | 上下文注入 | embedding/BM25 只用 `c.text`（`hybrid_index.py:49,74`）；prompt 只用 raw text（`prompts.py:36-38`） | 标题/章节/页码/表格表头前缀；Contextual Retrieval | "本公司/该指标/上述条款"无指代；文档标题不进 prompt；检索与生成双输 |
| 9 | anchor 元数据 | 仅 `title/source_uri/format`（`chunkers.py:79-83`） | section path、sheet/行范围、表头/单位、char offset、时效、版本 | 无法精确高亮/表格定位/时效过滤；F-13 高亮缺字段 |
| 10 | 策略配置 | 仅 `size/overlap` 从 Settings 注入（`bootstrap.py:166-168`）；`keep_table_whole/min_chunk_chars` 用默认（`types.py:31-34`） | 全字段可配 + 按文档类型/模型 profile | 全局单一策略；无法针对法规/年报/表格分别调参 |
| 11 | 碎片合并 | 仅要求同 page、非表格、≤2×size（`chunkers.py:61-70`） | 同 section 合并，且 ≤target | 可跨章节合并；合并块可达 1600 字符，超 target/超模型 |
| 12 | 边界规则 | 仅窗口尾部 40% 内找 7 个句读（`chunkers.py:24-29`） | 递归分隔符 + 条款/标题边界 + 数字保护 | 条款中间硬切；金额/日期/编号可能被切断；标题不作为边界 |
| 13 | 语义切分 | `SemanticChunker` 占位（`chunkers.py:91-95`） | 可选增强，结构优先 | 不实装是合理的（见第 9 节）；不作为一期缺口 |
| 14 | 生成预算 | `max_context_chars` 未使用（`config.py:118`） | 按预算裁剪/去重/排序 | 大表格/多命中可撑爆 prompt；上下文越长越"lost in the middle" |
| 15 | 评测/回归 | 仅窗口与表格整块两个测试（`tests/test_protocols.py:53-86`） | recall@k、引用准确、数值完整性、token 上限 | 无超限/表头/章节/数值测试；回归风险高 |
| 16 | 法规时效 | `Document.effective_date/expiry_date` 存在（`types.py:50-51`），chunk/anchor 未携带，检索不筛 | 时效随 chunk，检索过滤/提示 | 过期法规可能被引用；合规风险 |
| 17 | 重入/版本 | 同源重入 version+1，先删旧切片再 upsert（`ingest_service.py:188-206`） | 策略版本 + 原子重索引/影子索引 | 重索引失败会先丢旧切片；切分策略升级无版本标记 |

### 7.2 重点风险详解

**R1 大表格直投 embedding（最高优先级）**

- 证据：`chunkers.py:58` 对 `is_table and keep_table_whole` 直接返回整块；`csv.py:33` 整文件一表；`excel.py:34` 每 sheet 一表。
- 实测：中金所日行情 CSV 82,542 字符/块；即使按乐观的 3 字符/token 估算也 ≥2.7 万 token，远超 8,191；BGE-zh 512 token 更不可能。
- 后果：OpenAI 兼容端点返回 400 → `embedding.py:49-71` 重试后抛 `ProviderError` → `ingest_service.py:209-218` 将文档置 failed；若服务端静默截断，则尾部表格数据永远检索不到，且无告警。
- 次生影响：单个超长表格进入 BM25 会拉高平均文档长度、稀释其它 chunk 的分数；向量相似度也会被大量表格行平均掉。

**R2 PDF 无结构（年报/招股书主战场）**

- 证据：`pdf.py:21-29` 每页一个 block；无标题识别、无表格标记、无阅读顺序。
- 实测：三一/东方财富/中信证券年报 chunk 数 434/373/927，`section` 覆盖率均为 0%。
- 后果：检索命中"营业收入"段落时，生成端不知道它属于"第三节 管理层讨论与分析 > 主营业务分析"；引用卡片 section 为空；跨页段落被 page 边界硬切。

**R3 真实 DOCX 标题识别失效**

- 证据：`docx.py:13-15` 仅 `style.startswith("Heading")` 或 `"标题"`。
- 实测：上交所交易规则 492 段，样式分布 `Normal (Web):450 / Normal:12 / toc 1:11 / toc 2:19`，0 个 Heading；结果 1 个 block、19,854 字符、section=None。
- 后果：法规条款无法按章/节/条检索；所有 chunk 共享同一 section（None）；表格全部追加到文末且继承最后一个标题。

**R4 chunk 文本无上下文**

- 证据：`hybrid_index.py:74` 直接 `embed_documents([c.text ...])`；`hybrid_index.py:49` BM25 加 `chunk.text`；`prompts.py:36-38` 只拼 `hit.chunk.text`。
- 后果：标题、章节、页码、表格表头/单位都不进入 embedding/BM25/prompt；chunk 中出现"本公司""该指标""上述条款"时无法消歧；同一文档不同章节的相似句子难以区分。

**R5 字符计量与合并上限**

- 证据：`chunkers.py:61-70` 合并条件为 `len(chunks[-1].text) + len(piece) <= p.size * 2`；未校验 `chunks[-1].section`；`types.py:32` overlap 也是字符。
- 后果：默认 800 字符时合并块可达 1,600 字符；对 512-token 模型约 2–3 倍超限；不同章节的同页碎片可能被合并，section 语义被破坏。

**R6 全局单一策略**

- 证据：`bootstrap.py:166-168` 仅传 `size/overlap`；`ChunkPolicy` 其余字段默认；`IngestService` 对所有格式使用同一 policy（`ingest_service.py:199`）。
- 后果：法规需要 300–600 字段落、年报需要 500–800、表格需要行组，但系统只有一套 800/120；无法按格式/模型切换。

**R7 表格引用与数值完整性**

- 证据：`common.py:38-45` 表格转 `" | "` 文本；DOCX/CSV/XLSX 表格 `page=None`；`anchor` 无 sheet/行范围/表头/单位。
- 后果：引用卡片无法显示"Sheet1 第 12–20 行"；数值块可能缺少列标签/单位；表格切分后表头不重复，LLM 无法理解列含义。

**R8 重索引原子性**

- 证据：`ingest_service.py:203-206` 在 `upsert` 前调用 `delete_document(doc.id)`。
- 后果：如果新切片的 embedding/索引失败，旧切片已被删除，文档处于 failed 且索引缺失；存量迁移/切分策略升级时风险放大。

---

## 8. 改造候选 Backlog

### 8.1 优先级与成本口径

- **P0**：一期必做，直接消除接入失败/引用失真/合规风险；规则化、无新依赖、不改表结构。
- **P1**：一期可选或紧随 P0，显著提升检索/生成质量，仍以规则为主。
- **P2**：二期评估，涉及模型、LLM 调用、版面引擎或新存储结构。
- 成本口径（1 名熟悉代码的工程师）：S ≤0.5 天；M 1–2 天；L 3–5 天。含测试，不含大规模人工评测。

### 8.2 P0 改造候选（建议一期落地）

#### P0-1 表格行组化 + 表头重复 + 硬上限

| 项 | 内容 |
| --- | --- |
| 问题 | 表格整块不切（`chunkers.py:58`）；CSV/XLSX 整表（`csv.py:33`、`excel.py:34`）；实测 82,542 字符单块，超 embedding 上限 |
| 改造点 | ① 在 block 契约中增加可选 `rows`/`header`/`unit`（内存对象，不落库）；② 表格 ≤上限（如 8K 模型 1,500–2,000 字符）整块保留；③ 超限按行组切（10–40 行/块，不切行）；④ 每块重复表头 + 单位行；⑤ `anchor` 写入 `table_header/table_unit/sheet/row_start/row_end/part`；⑥ 单行超限时按单元格切并重复行标签 |
| 预期收益 | 消除 embedding 超限失败/静默截断；数值问答可定位到行；BM25 长度分布更合理 |
| 实现成本 | M（1–2 天） |
| 风险 | 表头识别错误（首行是标题/单位）；合并单元格；CSV 引号内换行；切分后 chunk 数增加、embedding 成本上升 |
| 验收标准 | 82,542 字符 CSV 切成多块且每块 ≤2,000 字符；每块含表头；切分前后数值多重集完全一致；100 份语料用 mock embedder 全部接入成功；新增 CSV/XLSX/DOCX/HTML 表格测试；193 pytest 全过 |

#### P0-2 确定性上下文前缀注入（embedding + BM25 + prompt）

| 项 | 内容 |
| --- | --- |
| 问题 | embedding/BM25/prompt 只看 raw text（`hybrid_index.py:49,74`、`prompts.py:36-38`）；`anchor.title` 不进生成上下文 |
| 改造点 | 新增纯函数 `context_prefix(chunk)`：从 `anchor.title`、`section/section_path`、`page`、`format`、`table_header/unit`、`effective_date` 生成 ≤100 token 前缀；embedding 输入 = 前缀 + `\n` + 正文；BM25 索引同样使用前缀文本；prompt 资料格式改为 `【来源 i｜标题｜章节｜页码】正文`；`chunk.text` 仍存原文，引用 snippet 不受污染 |
| 预期收益 | 指代消歧、同文档不同章节区分、引用可读性；低成本近似 Contextual Retrieval；不增加 LLM 调用 |
| 实现成本 | S（0.5–1 天） |
| 风险 | 前缀噪声/长度挤占正文；标题含分隔符/提示注入标记需转义；BM25 IDF 分布变化需评测 |
| 验收标准 | fake embedder 捕获的输入全部含前缀；prompt 资料含标题/章节/页码；同一 chunk 重载后前缀可重建（无需新列）；30 题检索评测 recall@5 相对提升 ≥10% 或不下降；193 pytest 全过 |

#### P0-3 结构识别与 section path（DOCX/HTML/PDF/TXT/MD）

| 项 | 内容 |
| --- | --- |
| 问题 | DOCX 仅 Heading 样式（`docx.py:13-15`）；HTML 忽略 h1–h6（`html.py:36-65`）；PDF 每页无标题（`pdf.py:21-29`）；实测 section 覆盖率为 0 |
| 改造点 | 新增 `core/ingest/headings.py`：统一标题正则（第 X 章/节/条、一、（一）、1.1、Markdown #、英文 PART/ITEM）；DOCX 用 `iter_inner_content()` 交错遍历段落/表格，标题识别加"短行 + 编号/加粗 + 非目录 + 非纯数值"回退；HTML 捕获 h1–h6 维护路径；PDF 逐页扫描标题行并维护路径；年报使用标准节名 allowlist；`section` 存 leaf，`anchor.section_path` 存完整路径（深度≤3、长度≤120） |
| 预期收益 | 法规按条检索、年报按节引用、公告按标题定位；citation.section 有值；context 前缀质量提升 |
| 实现成本 | M（1–2 天） |
| 风险 | 标题误判（实测宽松正则在三一年报命中 200 行、中信证券命中 100 行，含日期/数值/目录噪声）；需强规则 + allowlist + TOC 排除 + 精度抽检 |
| 验收标准 | 上交所规则 DOCX 产生 ≥20 个带 section 的 chunk；3 份年报 PDF chunk section 覆盖率 ≥60%；HTML h1 文档 section 覆盖 ≥80%；误判抽检 ≤5%；193 pytest 全过 |

#### P0-4 Token 预算守卫与全量策略配置

| 项 | 内容 |
| --- | --- |
| 问题 | 字符计量（`chunkers.py:11-15`）；合并块可达 2×size（`chunkers.py:67`）；`keep_table_whole/min_chunk_chars` 不可配（`bootstrap.py:166-168`） |
| 改造点 | ① 新增无依赖 `estimate_tokens(text)`：CJK 按 1 token/字、ASCII 数字/字母按 4 字符/token、标点按 1 token 的保守估算；② `ChunkPolicy` 增加 `max_tokens`（叙述默认 480）、`table_max_tokens`（表格单独配置，默认 1,500/512 模型 400）与 `chars_per_token`（默认 1.0）；`effective_chars = min(size, max_tokens×chars_per_token×0.85)`，表格上限 `min(table_max_chars, table_max_tokens×chars_per_token×0.85, 模型上限×0.8)`；③ 合并条件改为同 section 且总长 ≤ `effective_chars`；④ Settings 增加对应环境变量并全量注入 `ChunkPolicy`；⑤ 边界切分时保护数字/日期/百分比不跨块 |
| 预期收益 | 私有化 BGE-zh 512 token 下不截断；合并块不再超 target；模型切换可配置 |
| 实现成本 | M（1–2 天） |
| 风险 | 估算误差；过度保守导致 chunk 变小、数量增加；需要基准测试校准系数 |
| 验收标准 | 属性测试：任意中文/英文叙述输入，chunk 估算 token ≤ `max_tokens`；表格 chunk ≤ 单独的 `table_max_tokens` 且 ≤ 模型上限×0.8；`max_tokens=512` 时无超过 512 估算的叙述块；合并块 ≤ `effective_chars`；环境变量可控制全部 policy 字段；193 pytest 全过 |

#### P0-5 生成端上下文预算与去重

| 项 | 内容 |
| --- | --- |
| 问题 | `max_context_chars` 未使用（`config.py:118`）；top_k 命中可能包含超长表格/重叠块 |
| 改造点 | 在 `QAPipeline`/`build_qa_prompt` 前按融合分数累计字符/token 到预算；同一文档相邻重叠块去重；表格块优先保留表头 + 命中行；保证 Citation 编号与最终 hits 对齐；审计记录裁剪数量 |
| 预期收益 | 避免 prompt 超限；减少重复证据；缓解 lost-in-the-middle；生成更聚焦 |
| 实现成本 | S（0.5 天） |
| 风险 | 裁掉关键证据；需保留至少 1 条并优先高分；引用对齐测试 |
| 验收标准 | 任意查询 material 长度 ≤ `max_context_chars`；Citation 数量 = 实际使用 hits 数；现有问答/引用测试全过 |

#### P0-6 接入前切分校验与质量统计

| 项 | 内容 |
| --- | --- |
| 问题 | 超长表格/空 section/数值错位直到 embedding 才暴露；重索引先删旧切片（`ingest_service.py:203-206`） |
| 改造点 | 在 `upsert`/`delete_document` 之前增加纯函数校验：chunk 数、最大字符、最大估算 token、表格块是否含表头、section 覆盖率、表格数值多重集；违规时按 P0-1 自动切分或给出可操作 `IngestError`；统计写入现有审计 detail（无新表/列）；解析质量报告展示 |
| 预期收益 | 失败快速定位；防止坏索引；为后续 eval 提供基线数据；降低重索引丢数据风险 |
| 实现成本 | S（0.5–1 天） |
| 风险 | 额外线性扫描开销可忽略；阈值误报；需允许按文档类型配置 warn/fail |
| 验收标准 | 超限表格测试在 embedding 前报错/自动切分；审计 detail 含 chunk 统计；重索引失败时旧切片不被提前删除（与 P1-7 配合）；193 pytest 全过 |

### 8.3 P1 改造候选（一期可选/紧随 P0）

| ID | 改造 | 问题与改造点 | 收益 | 成本 | 风险 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- |
| P1-1 | 按文档类型的 policy profile | 全局 800/120 不适合法规/研报/表格；按 `Document.format` 或语料元数据选择 profile（法规 600/100、年报 800/120、研报 500/80、表格上限独立） | 同类文档参数最优；减少人工调参 | S–M | profile 过拟合；需基线评测 | 不同格式使用不同 policy 的测试；默认行为可回退；193 测试通过 |
| P1-2 | 小块检索、大块生成（父子/邻块扩展） | 检索命中 child 后，按 `doc_id + seq/section` 扩展同节邻块到预算；无需新表 | 答案上下文更完整；接近父文档检索效果 | M | 扩展过多引入噪声；跨 section 误扩 | 30 题答案完整度提升；引用仍指向 child；预算不超 |
| P1-3 | 表格 Markdown/行事实 + 单位/表头元数据 | `common.py:38-45` 纯行文本；改为 Markdown 表格，或生成"指标 + 期间 + 数值 + 单位"行事实；写入 anchor | 数值问答/BM25 精确召回提升 | M | 行事实生成规则复杂；表格结构异常 | TAT-QA 风格数值题准确率提升；数值多重集不变 |
| P1-4 | 法规时效与文号元数据 | `types.py:50-51` 的 effective/expiry 未进 chunk；写入 anchor，检索后过滤/提示 | 避免引用过期法规；合规 | S–M | 日期格式不统一；过滤误杀 | 过期法规查询被标记/拒答；有效法规正常召回 |
| P1-5 | PDF 页眉页脚去噪 + 英文 PART/ITEM 标题 | 年报每页重复公司名/声明；SEC 10-K/10-Q 结构未识别 | 减少噪声 chunk；SEC 文档可引用 Item | S–M | 误删合法重复表头/正文 | 噪声行比例下降；数值/条款不丢；10-K 标题覆盖 ≥70% |
| P1-6 | 切分质量评测集 | 无 recall/引用/数值指标；建立 30 题（年报数值、法规条款、表格、拒答、过期法规） | 改造可量化；防止回归 | M | 标注成本；题目偏差 | 记录 baseline；P0 后 recall@5 相对 +10%；引用页/节准确 ≥90%；数值 exact ≥95% |
| P1-7 | 重索引原子性与策略版本 | `delete_document` 先删（`ingest_service.py:203-206`）；`anchor.strategy_version` 标记；先校验后删/影子索引 | 迁移不丢旧索引；可追踪策略版本 | M | 存储/内存双份成本；实现复杂 | 重索引失败旧索引仍可查；全量重索引可回滚；策略版本可查询 |
| P1-8 | EDGAR/TXT 预处理 | 10.6MB full submission 含 SGML/XBRL；按 `<SEC-HEADER>`/`<DOCUMENT>` 分段、剥离 XBRL 标签 | 减少 17K 级无效 chunk；提升 SEC 检索 | S–M | 解析边界；文档格式变体 | 17,194 chunks 显著下降；关键 10-K 段落仍可检索；数值不丢 |

### 8.4 P2 改造候选（二期评估）

| ID | 问题（含二期原因） | 改造点 | 预期收益 | 成本 | 风险 | 验收标准（二期） |
| --- | --- | --- | --- | --- | --- | --- |
| P2-1 | LLM Contextual Retrieval（Anthropic 式）：每 chunk 一次 LLM 调用，成本/延迟/数据出域；一期确定性前缀未覆盖复杂指代 | LLM 生成 50–100 token chunk context，prompt caching，按文档价值选择性启用 | 接近 Anthropic 报告的 49%/67% 检索失败降幅；长文档/复杂指代改善 | L（3–5 天 + LLM 调用成本） | 成本、延迟、隐私/出域、上下文幻觉 | 试点 ≤100 文档，recall@5 相对 +15%；单文档成本 ≤阈值；审计可追溯；数据不出域 |
| P2-2 | Late Chunking：需要长上下文 embedding 模型与 token 级 pooling；当前 OpenAI 兼容接口与 numpy 索引不支持 | 接 BGE-M3/Qwen3-Embedding 等长上下文模型；全文 tokenize → chunk 区间 mean pooling → 重建向量索引 | 保留全文上下文，无额外 LLM 调用；改善指代/跨段语义 | L（模型替换 + 重索引） | 模型/维度切换、长文超限、相似度分布变化、重索引成本 | 对比基线 nDCG/recall 提升；上下文内文档比例达标；重建可回滚；数值题不下降 |
| P2-3 | SemanticChunker：结构缺口优先；语义切分收益不稳定、ingest 期 embedding 成本高、chunk 尺寸不可控 | 句级 embedding 相似度断点 + 最小/最大块约束 + 失败回退固定窗口 | 异构长叙述可能改善检索；作为结构切分的补充 | M–L + ingest embedding 成本 | 切分不稳定、引用漂移、成本/延迟、离线评测偏差 | 在 30 题评测集上显著优于结构基线才上线；chunk 尺寸 P95 可控；可开关/可回退 |
| P2-4 | 版面/表格引擎 + OCR：pypdf 无版面/阅读顺序；扫描件与复杂跨页表无法可靠解析 | 评估接入 Docling/MinerU/pdfplumber，OCR 按需；输出元素树 + 表格结构，保留 pypdf 兜底 | 阅读顺序、表格列结构、扫描件接入；提升年报/招股书表格问答 | L（依赖/部署/性能/许可证） | 新依赖体积、性能、许可证、解析失败回归 | 50 份复杂 PDF 对照：表格列准确率/阅读顺序提升；资源占用达标；引擎失败可回退 pypdf |
| P2-5 | RAPTOR / GraphRAG：LLM 摘要/图构建成本高、需新存储结构、金融表格保真度差、评测复杂 | 建摘要树/实体图作为独立索引层，不替换主索引；按语料选择性构建 | 主题型/多跳/跨文档问题改善；与现有 chunk 检索互补 | L（LLM + 存储 + 运维） | 成本、复杂度、摘要失真、与权限/版本体系集成 | 主题/多跳题集显著提升；独立开关；数值题不劣化；成本可控 |
| P2-6 | 多向量/ColBERT、表格 QA Agent、跨文档实体对齐：复杂度高，收益需大规模评测验证 | 引入 late interaction、表格专用 QA 流程或实体链接；先做离线 A/B | 细粒度数值/实体问答提升；复杂表格多步推理 | L（依赖 + 评测） | 延迟、依赖、评测不足、维护成本 | 特定场景 A/B 显著优于基线；不影响主链路 SLA；可灰度/回退 |

---

## 9. 不建议做的事及理由

| 不建议事项 | 理由 | 替代方案 |
| --- | --- | --- |
| 一期实装 `SemanticChunker` | Chroma 与语义切分成本研究均显示收益不稳定；ingest 期需逐句 embedding，成本/延迟高；chunk 尺寸不可控，引用不稳定 | 结构 + 长度兜底 + P0 前缀；语义切分留 P2 |
| 一期做 RAPTOR / GraphRAG | 需要大量 LLM 摘要/图构建；新增树/图存储；金融表格数值不因摘要保真；当前无评测证明收益 | 父子/邻块扩展；RAPTOR/GraphRAG 二期 |
| 一期做 Late Chunking | 需要长上下文 embedding 模型与 token 级输出；当前 OpenAI 兼容接口与 numpy 索引不支持；整篇年报超上下文 | 确定性上下文前缀；模型升级后再评估 |
| 全量 LLM Contextual Retrieval | 每 chunk LLM 调用，成本、延迟、数据出域；金融敏感数据合规风险 | P0-2 确定性前缀；仅对高价值文档做 P2 试点 |
| 引入 OCR/版面引擎（一期） | 违反"一期不做 OCR/版面引擎"约束；测试语料均有文本层；新依赖/部署成本/许可证需评审 | pypdf 兜底；二期评估 Docling/MinerU |
| 把 size 调到 2000+ 以减少 chunk 数 | 检索粒度变粗、语义稀释；512-token 模型直接截断；prompt 成本上升；lost-in-the-middle 更严重 | token 预算内 256–1,024 token；表格单独行组 |
| 按固定页切分所有文档 | 页大小差异大（实测页均 930–1,397、最大 6,576）；页边界不是语义边界 | 页作为定位字段，不作为切分边界 |
| 单行/单元格级切分 | 丢失表头/列语义，数值问答不可用；索引条目爆炸 | 行组 + 表头重复 + 行标签 |
| 修改 SQLite 表结构加 context 列 | 一期约束禁止；迁移/兼容成本高；`anchor` JSON 足够扩展 | 全部元数据进 `anchor`（P0-2/P0-3/P1-3） |
| 把标题/章节只存元数据、不注入文本 | embedding/BM25/prompt 看不到，检索与生成无收益；引用卡片之外无价值 | P0-2 前缀注入 embedding/BM25/prompt |
| 跨文档语义聚类/全局重切 | 破坏文档版本、权限、审计与引用；结果不稳定；难以增量更新 | 文档内结构切分 + 元数据过滤 |
| 用 pypdf 启发式"精确抽取"复杂表格 | 无版面/阅读顺序，列错位与合并单元格不可靠；会造成虚假置信 | 标记 PDF 表格不可靠；二期上引擎 |
| 为长文档盲目增加 top_k | 引入更多噪声与重复；prompt 超限；不解决 chunk 质量问题 | 预算内裁剪 + 去重 + rerank |

---

## 10. 验收与实施建议

### 10.1 全局验收指标

| 指标 | 当前基线 | 一期目标 | 测量方法 |
| --- | --- | --- | --- |
| pytest | 193 全过 | 保持 193+ 新增用例全过 | `pytest -q` |
| ruff | 0 告警 | 保持 0 | `ruff check src` |
| 100 份语料接入 | 未系统测量；大 CSV 预计失败 | mock embedder 100% 成功；真实 embedding 无长度 400 | 只读脚本遍历 `docs/测试资料` |
| 叙述块最大字符 | ≤800（默认） | P95 ≤800；硬上限 ≤`effective_chars` | 统计 chunk 长度 |
| 估算 token 上限 | 无 | 叙述 chunk ≤`max_tokens`（默认 480，512 模型可配）；表格 chunk ≤`table_max_tokens` 且 ≤ 模型上限×0.8 | `estimate_tokens` 属性测试 |
| 表格块上限 | 82,542 字符 | ≤1,500–2,000 字符（8K 模型）/≤400（512 模型），行组切分 | 表格样本 + 100 语料 |
| 表格表头 | 无保证 | 每个表格块含表头 + 单位行 | 结构断言 |
| 数值完整性 | 未测 | 切分前后数值多重集一致 | 正则多重集断言 |
| section 覆盖 | PDF 0%、DOCX 0% | DOCX 法规 ≥80%、年报 PDF ≥60%、HTML ≥80% | chunk 统计 |
| 上下文前缀 | 无 | 有元数据的 chunk 100% 带前缀 | fake embedder 捕获 |
| 生成预算 | 未限制 | material ≤`max_context_chars` | prompt 构造测试 |
| 检索质量 | 无基线 | 30 题 recall@5 相对 +10%；引用页/节准确 ≥90%；数值 exact ≥95% | 人工标注评测集 |
| 引用定位 | 仅 page/section（大量为空） | 100% 引用至少含文档 + 页/章节/表行之一 | Citation 抽样 |

### 10.2 实施顺序与回滚

1. **第 0 步（0.5 天）**：建立评测集与基线（30 题、100 语料接入统计、当前 chunk 分布），记录当前失败样本。
2. **第 1 步（2–3 天）**：P0-1 表格行组化 + P0-6 接入校验；先解决"接不进去"的问题。
3. **第 2 步（2 天）**：P0-2 上下文前缀 + P0-4 token 守卫；再做 P0-3 结构识别。
4. **第 3 步（1 天）**：P0-5 生成预算 + 回归测试 + 全量语料冒烟。
5. **第 4 步（按需）**：P1-1 profile、P1-2 邻块扩展、P1-6 评测固化。
6. **回滚**：保留 `strategy_version`；新旧策略可切换；重索引前备份 SQLite（项目数据在 D 盘，禁止 C 盘）；失败时回退旧版本。

### 10.3 存量文档迁移

- 现有 chunks 已落 SQLite（`sqlite_store.py:68-80`），新增前缀/section/表头不会自动生效；需按 `source_uri` 重入（`ingest_service.py:188-206` 的 version+1 机制）或提供管理端"全量重索引"。
- **注意**：当前重入在 `upsert` 前删除旧切片（`ingest_service.py:203-206`）；迁移前应先落地 P0-6 校验与 P1-7 原子重索引，避免失败导致旧索引丢失。
- `anchor.strategy_version` 用于标记"该 chunk 由哪版切分器产生"，便于灰度与回滚；无需新增列。

### 10.4 测试补充清单

| 类型 | 用例 |
| --- | --- |
| 单元 | 表格行组切分、表头/单位重复、单行超限、数值多重集；标题正则正/负样本；section path 深度/长度；token 估算中英/表格；合并不得跨 section；前缀转义 |
| 集成 | CSV 82K 字符接入（mock embedder）；DOCX 法规 section 输出；PDF 年报 section 覆盖；HTML h1；XLSX sheet/行号；100 语料冒烟 |
| 属性 | 任意 chunk 估算 token ≤上限；任意表格数值多重集不变；任意合并块 ≤effective_chars |
| 回归 | 现有 193 pytest；`ruff check src`；引用编号对齐；权限过滤不变；重入 version+1 |

---

## 11. 附录

### 11.1 代码证据索引

| 文件 | 关键行 | 事实 |
| --- | --- | --- |
| `src/finrag_saturn/core/ingest/chunkers.py` | 8 | 句读集合 `。！？；\n.!?;` |
| 同上 | 11–35 | 固定字符窗口 + 尾部 40% 边界 + 重叠 |
| 同上 | 24–29 | 仅在窗口尾部 40% 找边界，找不到硬切 |
| 同上 | 34 | `start = max(end - overlap, start + 1)` |
| 同上 | 58 | 表格整块不切 |
| 同上 | 61–70 | 碎片合并：同 page、非表格、≤2×size，未校验 section |
| 同上 | 77–83 | page/section 透传；anchor 仅 title/source_uri/format |
| 同上 | 91–95 | SemanticChunker 占位 |
| `src/finrag_saturn/types.py` | 27–34 | `ChunkPolicy` 默认 800/120/keep_table/min 50 |
| 同上 | 50–51 | Document effective_date/expiry_date |
| 同上 | 73–85 | Chunk 字段：page/section/anchor/is_table |
| `src/finrag_saturn/config.py` | 113–114 | `chunk_size=800, chunk_overlap=120` |
| 同上 | 118 | `max_context_chars=8000`（未使用） |
| `src/finrag_saturn/bootstrap.py` | 165–168 | 仅 size/overlap 注入 ChunkPolicy |
| `src/finrag_saturn/adapters/parsers/common.py` | 27–35 | `make_block` 固定键 |
| 同上 | 38–45 | `table_text` 以 " \| " 连接单元格 |
| `src/finrag_saturn/adapters/parsers/pdf.py` | 21–29 | 每页一个 block，无 section/表格 |
| `src/finrag_saturn/adapters/parsers/docx.py` | 13–15 | 仅 Heading/标题 样式 |
| 同上 | 36–50 | 段落分节；表格追加文末，继承最后 section |
| `src/finrag_saturn/adapters/parsers/html.py` | 28–34 | 正文 flush，无 h1–h6 处理 |
| 同上 | 36–65 | 表格单独块；正文块无 section |
| `src/finrag_saturn/adapters/parsers/excel.py` | 31–35 | 每 sheet 一个整表 block |
| `src/finrag_saturn/adapters/parsers/csv.py` | 28–33 | 整文件一个整表 block |
| `src/finrag_saturn/adapters/parsers/text.py` | 16–19 | 整文件一个 block |
| `src/finrag_saturn/adapters/stores/hybrid_index.py` | 49 | BM25 直接索引 `chunk.text` |
| 同上 | 74 | embedding 直接 `c.text` |
| 同上 | 135–145 | 权限过滤仅 corpus/level |
| `src/finrag_saturn/adapters/stores/sqlite_store.py` | 68–80 | chunks 表结构（anchor JSON，无 context 列） |
| 同上 | 564–617 | save/load chunks |
| `src/finrag_saturn/services/ingest_service.py` | 188–206 | 同源重入 version+1；先删旧切片再 upsert |
| `src/finrag_saturn/core/generation/prompts.py` | 36–38 | prompt 仅拼 raw chunk text |
| `src/finrag_saturn/core/generation/citations.py` | 20–28 | Citation 取 page/section/anchor.title |
| `src/finrag_saturn/core/retrieval/bm25.py` | 7–25 | 中文双字 bigram + 数值完整词元（现有优势） |
| `src/finrag_saturn/adapters/openai_compat/embedding.py` | 49–71 | 直接 POST 原文，无长度校验 |
| `tests/test_protocols.py` | 53–86 | 仅窗口/表格整块两个切片测试 |

### 11.2 实测数据汇总

| 样本 | 关键数字 |
| --- | --- |
| 三一重工年报 | 250 页；页均 930、页最大 2,506；434 chunks；section 0% |
| 东方财富年报 | 181 页；页均 1,156、页最大 2,656；373 chunks；section 0% |
| 中信证券年报 | 389 页；页均 1,397、页最大 6,576；927 chunks；section 0% |
| 上交所交易规则 DOCX | 492 段；Normal (Web) 450、Normal 12、toc 1 11、toc 2 19；1 block；19,854 字符；31 chunks；section None |
| 中金所 CSV | 82,542 字符；1 个表格 chunk |
| 贵州茅台日行情 CSV | 16,523 字符；1 个表格 chunk |
| 统计局 CPI XLSX | 1,246 字符；1 个表格 chunk |
| Apple 10-K full submission TXT | 10,902,198 字符；17,194 chunks；chunk 0.45s |

### 11.3 外部来源汇总（检索日期 2026-11-16）

1. [Anthropic: Introducing Contextual Retrieval](https://www.anthropic.com/news/contextual-retrieval)
2. [Anthropic Docs: Contextual Retrieval](https://docs.anthropic.com/en/docs/build-with-claude/contextual-retrieval)
3. [Dense X Retrieval (arXiv:2312.06648)](https://arxiv.org/abs/2312.06648)
4. [RAPTOR (arXiv:2401.18059)](https://arxiv.org/abs/2401.18059)
5. [Late Chunking (arXiv:2409.04701)](https://arxiv.org/abs/2409.04701)
6. [Jina AI: Late Chunking](https://jina.ai/news/late-chunking-in-long-context-embedding-models/)
7. [Chroma: Evaluating Chunking Strategies for Retrieval](https://research.trychroma.com/evaluating-chunking)
8. [Is Semantic Chunking Worth the Computational Cost? (arXiv:2410.13070)](https://arxiv.org/abs/2410.13070)
9. [Pinecone: Chunking Strategies](https://www.pinecone.io/learn/chunking-strategies/)
10. [LlamaIndex Node Parsers](https://docs.llamaindex.ai/en/stable/module_guides/loading/node_parsers/modules/)
11. [LangChain RecursiveCharacterTextSplitter](https://python.langchain.com/docs/how_to/recursive_text_splitter/)
12. [Unstructured Chunking](https://docs.unstructured.io/open-source/core-functionality/chunking)
13. [Docling (arXiv:2408.09869)](https://arxiv.org/abs/2408.09869)
14. [Docling 仓库](https://github.com/docling-project/docling)
15. [MinerU (arXiv:2409.18839)](https://arxiv.org/abs/2409.18839)
16. [MinerU 仓库](https://github.com/opendatalab/MinerU)
17. [RAGFlow](https://github.com/infiniflow/ragflow)
18. [FinanceBench (arXiv:2311.11944)](https://arxiv.org/abs/2311.11944)
19. [FinQA (arXiv:2109.00122)](https://arxiv.org/abs/2109.00122)
20. [TAT-QA (arXiv:2105.07624)](https://arxiv.org/abs/2105.07624)
21. [OpenAI Embeddings 指南](https://platform.openai.com/docs/guides/embeddings)
22. [BAAI/bge-large-zh-v1.5](https://huggingface.co/BAAI/bge-large-zh-v1.5)
23. [BGE-M3 (arXiv:2402.03216)](https://arxiv.org/abs/2402.03216)
24. [Qwen3-Embedding (arXiv:2506.05176)](https://arxiv.org/abs/2506.05176)
25. [GraphRAG (arXiv:2404.16130)](https://arxiv.org/abs/2404.16130)
26. [Lost in the Middle (arXiv:2307.03172)](https://arxiv.org/abs/2307.03172)
27. [Financial Report Chunking for Effective Retrieval Augmented Generation（2025 预印本，按标题检索）](https://arxiv.org/search/?query=Financial+Report+Chunking+for+Effective+Retrieval+Augmented+Generation&searchtype=all)

### 11.4 建议的上下文前缀模板

```text
【{title}｜{section_path}｜第{page}页】
{text}
```

法规/制度：

```text
【{title}｜{article_no}｜{section_path}｜生效 {effective_date}】
{text}
```

表格：

```text
【{title}｜{section_path}｜表：{table_title}｜单位：{unit}｜行 {row_start}-{row_end}】
{table_header}
{table_rows}
```

约束：前缀 ≤100 token；对 `｜`、换行、`<<<资料开始>>>` 等标记做转义；`chunk.text` 保持原文，前缀在索引/提示阶段计算，避免存储重复。

---

## 12. 给架构师的决策点

1. **部署 embedding 模型是什么？** 若私有化 `bge-large-zh-v1.5`，一期必须把 `max_tokens` 降到 512 并按 300–400 中文字符切；若继续 `text-embedding-3-small`，叙述块可保留 800 字符，但表格仍必须切。
2. **section path 存哪里？** 建议 `anchor.section_path`，`section` 保留 leaf 以兼容现有 Citation；不新增列。
3. **前缀是否进入 `chunk.text`？** 建议不进入；在 embedding/BM25/prompt 三处分别计算，保持引用 snippet 干净、避免迁移。
4. **年报标题识别策略？** 建议"强正则 + 标准节名 allowlist + TOC 排除"，先保证精度，再逐步扩大召回。
5. **存量重索引窗口？** 建议先做 P0-6/P1-7，再全量重入；重入期间保留旧索引可查。
6. **一期验收是否引入人工评测？** 建议至少 30 题小评测集；否则无法证明 P0 前缀/章节改造的收益。

---

> 本报告仅做分析与方案设计，未修改 `src/`、`tests/`、配置或 README，未执行 git 写操作。所有改造建议均需在后续实施阶段经代码评审、测试与真实 embedding 端点验证后落地。
