<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/saturn-logo-on-dark.svg">
    <img src="assets/brand/saturn-logo-on-light.svg" alt="FinRAG Saturn" width="440">
  </picture>
</p>

# FinRAG Saturn

> 面向金融行业的 RAG 知识问答库
> A retrieval-augmented generation knowledge base for finance.

FinRAG Saturn 是一个本地优先、可溯源的金融文档 RAG 问答库。它把财报、研报、公告、监管文件等金融文档转换为可检索的知识库，并通过混合检索和带引用的回答帮助用户定位到原文。

## 核心特性

- **混合检索**：BM25 关键字检索 + 向量语义检索，使用 RRF（Reciprocal Rank Fusion）融合
- **本地持久化**：SQLite 单文件存储文档、文本块和向量，无需部署外部服务
- **可溯源回答**：每个关键结论要求模型标注 `[n]` 引用，UI 展示文件名、页码、工作表、行号与原文片段
- **多格式解析**：PDF（逐页）、Markdown/TXT（标题结构）、DOCX（标题与表格）、Excel/CSV（按行）
- **模型可插拔**：默认 OpenAI 兼容协议，可接入 DeepSeek、Qwen、Moonshot、OpenAI 或本地 OpenAI 兼容服务
- **离线降级**：未配置 API Key 时仍可导入文档并使用 BM25 检索
- **提示注入防护**：检索内容视为不可信数据，禁止模型执行资料中的指令
- **Streamlit UI**：知识库上传、文档管理、问答与检索调试界面

## 架构

```text
                    ┌──────────────────────────────┐
文档 (PDF/MD/TXT/   │  loaders → chunking →        │
DOCX/XLSX/CSV) ───► │  embeddings (optional)       │
                    └──────────────┬───────────────┘
                                   ▼
                    ┌──────────────────────────────┐
                    │ SQLite: documents/chunks/    │
                    │ embeddings + revision         │
                    └──────────────┬───────────────┘
                                   ▼
             ┌─────────────────────────────────────────┐
             │ BM25 (local) ──┐                        │
             │                ├── RRF fusion → top_k   │
             │ Dense search ──┘                        │
             └──────────────────┬──────────────────────┘
                                ▼
                 ┌──────────────────────────────┐
                 │ QA prompt with numbered      │
                 │ sources → chat model         │
                 └──────────────┬───────────────┘
                                ▼
                 回答 + 引用 (文件名/页/行/片段)
```

## 技术选型

各技术层（解析、切分、Embedding、向量存储、检索、重排、生成、评测、安全）的候选方案对比、评分矩阵与演进路线见 [`docs/rag-tech-selection.md`](docs/rag-tech-selection.md)。

## 安装

要求 Python 3.10+。

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -e ".[ui]"
```

只使用库、不需要 Streamlit 时：

```bash
pip install -e .
```

## 快速开始

### Python 库

```python
from finrag_saturn import FinRAGSaturn

with FinRAGSaturn() as rag:
    document = rag.add_file("data/reports/2024_annual_report.pdf")
    print(document.title, document.chunk_count)

    hits = rag.search("2024 年营业收入是多少？", top_k=5)
    for hit in hits:
        print(hit.rank, hit.title, hit.page, hit.text[:80])

    answer = rag.ask("2024 年营业收入和净利润分别是多少？")
    print(answer.text)
    for citation in answer.citations:
        print(citation.number, citation.title, citation.page, citation.snippet)
```

未配置聊天模型时，`add_file` 和 `search` 仍然可用；`ask` 会抛出 `ConfigurationError`。

完整示例见 [`examples/quickstart.py`](examples/quickstart.py)，可使用 [`examples/sample_financial_report.md`](examples/sample_financial_report.md) 直接体验：

```bash
python examples/quickstart.py
```

### Streamlit UI

```bash
streamlit run src/finrag_saturn/ui/streamlit_app.py
```

在侧边栏填写 API Base URL、API Key、Chat 模型和 Embedding 模型。API Key 仅保存在当前浏览器会话，不写入数据库。知识库管理与检索无需 API Key；问答需要聊天模型。

## 界面与品牌

![FinRAG Saturn Streamlit 界面](docs/ui-preview.png)

前端采用「深空金环」视觉：深海军蓝背景、土星金强调色，轨道环隐喻分层知识与多级检索。主题定义在 `.streamlit/config.toml`，品牌组件样式在 `streamlit_app.py`。

- 品牌素材与图标：[`assets/brand/`](assets/brand)
- 完整设计规范：[`docs/design-system.md`](docs/design-system.md)

## 配置

所有配置均支持环境变量（前缀 `FINRAG_`），也可以通过 `Settings` 直接传入。API Key 的 `repr` 已隐藏，不会被日志意外打印。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `FINRAG_BASE_URL` | `https://api.openai.com/v1` | OpenAI 兼容接口地址，含 `/v1`（如果服务需要） |
| `FINRAG_API_KEY` | 空 | Chat/Embedding 共用密钥；本地无鉴权服务可留空 |
| `FINRAG_CHAT_MODEL` | `gpt-4o-mini` | 问答模型 |
| `FINRAG_ENABLE_EMBEDDINGS` | `true` | 关闭后仅使用 BM25，无需 Embedding API |
| `FINRAG_EMBEDDING_MODEL` | `text-embedding-3-small` | 向量模型 |
| `FINRAG_EMBEDDING_BASE_URL` | 空 | Embedding 独立接口地址，留空复用 `base_url` |
| `FINRAG_EMBEDDING_API_KEY` | 空 | Embedding 独立密钥，留空复用 `api_key` |
| `FINRAG_DB_PATH` | `data/finrag.db` | SQLite 数据库路径 |
| `FINRAG_CHUNK_SIZE` | `800` | 文本块目标字符数（>=100） |
| `FINRAG_CHUNK_OVERLAP` | `120` | 文本块重叠字符数（0 <= overlap < size） |
| `FINRAG_TOP_K` | `5` | 默认返回条数 |
| `FINRAG_CANDIDATE_K` | `30` | 单路召回候选数（>= top_k） |
| `FINRAG_RRF_K` | `60` | RRF 常数 |
| `FINRAG_MAX_CONTEXT_CHARS` | `8000` | 送入模型的资料字符预算 |
| `FINRAG_EMBEDDING_BATCH_SIZE` | `32` | Embedding 批大小 |
| `FINRAG_TIMEOUT` | `60` | HTTP 超时（秒） |
| `FINRAG_MAX_RETRIES` | `3` | 429/5xx/网络错误重试次数 |

示例配置见 [`.env.example`](.env.example)。注意：项目不会自动读取 `.env` 文件，请通过 shell、进程管理器或 Streamlit 侧边栏设置。

### 模型服务示例

DeepSeek：

```bash
FINRAG_BASE_URL=https://api.deepseek.com/v1
FINRAG_CHAT_MODEL=deepseek-chat
FINRAG_ENABLE_EMBEDDINGS=false
```

本地 OpenAI 兼容服务（如 Ollama 的 `/v1` 接口）可以在不设置 API Key 的情况下使用：

```bash
FINRAG_BASE_URL=http://localhost:11434/v1
FINRAG_CHAT_MODEL=qwen2.5:7b
FINRAG_ENABLE_EMBEDDINGS=false
```

## 支持的文档格式

| 格式 | 解析方式 | 引用元数据 |
| --- | --- | --- |
| PDF | pypdf 逐页提取 | 页码（1-based） |
| Markdown | 标题层级追踪，按章节切分 | 标题路径 |
| TXT | UTF-8 / GB18030 编码回退 | 无 |
| DOCX | 段落、标题与表格文本 | 标题路径 |
| XLSX / XLSM | openpyxl `data_only`，按行转文本 | 工作表 + 行号 |
| CSV | 分隔符嗅探，按行转文本 | 行号 |

同一 `source_path` 的内容哈希未变化时不会重复入库；内容变化时会替换该文档的文本块和向量。

## 检索与引用

- 中文使用重叠二元组，英文与数字使用词元；不依赖 jieba 等分词包。
- 文本块不跨页、不跨工作表，保证引用定位精度。
- BM25 与向量检索各取 `candidate_k` 个候选，使用 RRF 融合后返回 `top_k`。
- 只有当前 Embedding 模型写入的向量参与向量检索；向量检索失败时自动降级为 BM25。
- 回答 prompt 要求模型只依据检索资料作答并使用 `[n]` 引用；解析 `[1]` 和 `【1】` 两种格式，并校验引用编号范围。

## 开发与测试

```bash
pip install -e ".[dev,ui]"
pytest -q
ruff check .
```

测试不访问真实模型 API：使用 fake chat/embedding 和 `httpx.MockTransport` 覆盖完整链路。

## 目录结构

```text
finrag-saturn/
├── .streamlit/config.toml    # 深空金环主题
├── assets/brand/             # Logo、应用图标与品牌素材
├── docs/design-system.md     # 视觉设计规范
├── docs/rag-tech-selection.md # RAG 分层选型对比
├── src/finrag_saturn/
│   ├── engine.py             # FinRAGSaturn 门面
│   ├── storage.py            # SQLite 持久化
│   ├── bm25.py / retrieval.py
│   ├── chunking.py / tokenization.py
│   ├── loaders/              # PDF/MD/TXT/DOCX/XLSX/CSV
│   ├── providers/            # OpenAI 兼容 chat/embedding + prompt
│   └── ui/streamlit_app.py
├── tests/
├── examples/
└── pyproject.toml
```

## 安全说明

- API Key 不写入数据库，不出现在 `Settings` 的 `repr` 中。
- 模型错误仅包含状态码和截断后的响应体，不包含请求 Header。
- 检索到的文档内容被视为不可信数据；prompt 明确禁止执行其中的指令，并限制上下文长度。
- 本工具不会自动访问文档中的链接或执行文档中的代码。

## 已知限制与后续计划

- 暂不支持扫描版 PDF 的 OCR；电子版 PDF 的多栏、表格和 CID 中文字体也可能提取不完整。
- 暂不支持 `.xls`、密码保护的文档、图片与音视频。
- 暂未集成 jieba/金融词典、reranker、查询改写、流式输出、多轮记忆和元数据过滤。
- 向量以本地内存矩阵计算，适合中小规模知识库；超大规模场景可替换为专用向量数据库。
- 嵌入模型变更后不会自动重嵌入历史文档，需要重建知识库。

## 命名

- **FinRAG**：Finance + Retrieval-Augmented Generation
- **Saturn**：土星环象征分层知识组织与多级检索
