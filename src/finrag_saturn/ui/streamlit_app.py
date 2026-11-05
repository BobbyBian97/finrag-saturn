"""Streamlit UI: knowledge base management and grounded Q&A."""

from __future__ import annotations

import base64
import dataclasses
import html
from pathlib import Path
from typing import Any

import streamlit as st

from finrag_saturn import FinRAGSaturn, Settings
from finrag_saturn.errors import FinRAGError
from finrag_saturn.loaders import supported_extensions
from finrag_saturn.models import Answer, Citation, Document, SearchHit

_BRAND_DIR = Path(__file__).resolve().parents[3] / "assets" / "brand"
_APP_ICON = _BRAND_DIR / "saturn-app-icon-128.png"
_MARK_SVG = _BRAND_DIR / "saturn-mark.svg"


def _load_mark_data_uri() -> str:
    try:
        svg = _MARK_SVG.read_text(encoding="utf-8")
    except OSError:
        return ""
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


_MARK_DATA_URI = _load_mark_data_uri()

st.set_page_config(
    page_title="FinRAG Saturn",
    page_icon=str(_APP_ICON) if _APP_ICON.exists() else "🪐",
    layout="wide",
    initial_sidebar_state="expanded",
)

_BRAND_CSS = """
:root {
  color-scheme: dark;
  --fs-void: #070c16;
  --fs-night: #0b1220;
  --fs-surface: #111a2b;
  --fs-surface-2: #162135;
  --fs-line: rgba(232, 237, 247, 0.08);
  --fs-line-strong: rgba(232, 237, 247, 0.15);
  --fs-text: #e8edf7;
  --fs-muted: #93a0b8;
  --fs-gold: #e3b353;
  --fs-gold-bright: #f4d68c;
  --fs-gold-deep: #b9852f;
  --fs-ice: #8fb7d9;
  --fs-success: #6fcf97;
  --fs-danger: #e57373;
  --fs-radius: 16px;
  --fs-font-sans: Inter, "Segoe UI", "PingFang SC", "Microsoft YaHei", "Noto Sans SC",
    system-ui, sans-serif;
  --fs-font-mono: "JetBrains Mono", "SFMono-Regular", Consolas, "Liberation Mono", monospace;
}

html, body, [class*="css"] {
  font-family: var(--fs-font-sans);
}

.stApp {
  background:
    radial-gradient(1100px 620px at 88% -12%, rgba(227, 179, 83, 0.13), transparent 62%),
    radial-gradient(900px 560px at -10% 0%, rgba(143, 183, 217, 0.08), transparent 58%),
    linear-gradient(180deg, #0c1424 0%, #090f1b 46%, #070c16 100%);
  color: var(--fs-text);
}

[data-testid="stHeader"] { background: transparent; }
[data-testid="stToolbar"] { right: 1.1rem; }
[data-testid="stAppDeployButton"] { display: none; }
.block-container { padding: 2.4rem 2.2rem 4rem; max-width: 1180px; }

h1, h2, h3 { color: var(--fs-text); letter-spacing: -0.01em; }
[data-testid="stMarkdownContainer"] h1,
[data-testid="stMarkdownContainer"] h2,
[data-testid="stMarkdownContainer"] h3,
[data-testid="stMarkdownContainer"] h4,
[data-testid="stMarkdownContainer"] h5,
[data-testid="stMarkdownContainer"] h6 {
  font-family: var(--fs-font-sans) !important;
}
[data-testid="stMarkdownContainer"] p { color: #d7deea; }
[data-testid="stCaptionContainer"] { color: var(--fs-muted); }

.saturn-hero {
  position: relative;
  display: flex;
  align-items: center;
  gap: 22px;
  padding: 24px 28px;
  margin-bottom: 1.4rem;
  overflow: hidden;
  border: 1px solid rgba(227, 179, 83, 0.2);
  border-radius: 24px;
  background: linear-gradient(
    135deg,
    rgba(22, 33, 53, 0.92) 0%,
    rgba(13, 21, 36, 0.72) 58%,
    rgba(11, 18, 32, 0.6) 100%
  );
  box-shadow: 0 28px 70px -38px rgba(0, 0, 0, 0.95), inset 0 1px 0 rgba(255, 255, 255, 0.05);
}
.saturn-hero::before,
.saturn-hero::after {
  content: "";
  position: absolute;
  right: -120px;
  width: 560px;
  height: 190px;
  border: 1px solid rgba(227, 179, 83, 0.16);
  border-radius: 50%;
  pointer-events: none;
  transform: rotate(-14deg);
}
.saturn-hero::before { top: -74px; }
.saturn-hero::after { top: 10px; width: 680px; height: 230px; opacity: 0.55; }
.saturn-hero > * { position: relative; z-index: 1; }
.saturn-hero__mark {
  flex: 0 0 auto;
  width: 112px;
  height: 112px;
  filter: drop-shadow(0 14px 26px rgba(227, 179, 83, 0.14));
}
.saturn-hero__mark-fallback { flex: 0 0 auto; font-size: 3.2rem; line-height: 1; }
.saturn-hero .saturn-hero__eyebrow {
  margin-bottom: 0.35rem;
  color: var(--fs-gold);
  font-size: 0.68rem;
  font-weight: 600;
  letter-spacing: 0.24em;
}
.saturn-hero .saturn-hero__title {
  margin: 0;
  padding: 0;
  font-family: var(--fs-font-sans);
  font-size: clamp(1.9rem, 3.2vw, 2.7rem);
  font-weight: 650;
  line-height: 1.06;
  letter-spacing: -0.02em;
}
.saturn-hero__title span { color: var(--fs-gold-bright); }
.saturn-hero .saturn-hero__tagline {
  margin: 0.45rem 0 0;
  color: var(--fs-muted);
  font-family: var(--fs-font-sans);
  font-size: 0.94rem;
  letter-spacing: 0.04em;
}
.saturn-hero__chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-left: auto;
  max-width: 320px;
  justify-content: flex-end;
}
.saturn-chip {
  padding: 6px 11px;
  border: 1px solid rgba(227, 179, 83, 0.25);
  border-radius: 999px;
  background: rgba(227, 179, 83, 0.06);
  color: #e9d4a4;
  font-size: 0.68rem;
  font-weight: 500;
  letter-spacing: 0.08em;
  white-space: nowrap;
}

[data-testid="stSidebar"] {
  border-right: 1px solid var(--fs-line);
  background: linear-gradient(180deg, #0a111e 0%, #0c1526 100%);
}
[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p { color: var(--fs-muted); }
[data-testid="stSidebar"] hr { border-color: var(--fs-line); }
.saturn-sidebar-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 0 14px;
  margin-bottom: 14px;
  border-bottom: 1px solid var(--fs-line);
}
.saturn-sidebar-brand img { width: 32px; height: 32px; }
.saturn-sidebar-brand span {
  color: var(--fs-text);
  font-size: 1rem;
  font-weight: 600;
  letter-spacing: -0.01em;
}
.saturn-sidebar-brand b { color: var(--fs-gold-bright); font-weight: 600; }

[data-testid="stTabs"] [role="tablist"],
[data-testid="stTabs"] [data-baseweb="tab-list"] {
  gap: 0.4rem;
  border-bottom: 1px solid var(--fs-line);
}
[data-testid="stTabs"] [role="tab"],
[data-testid="stTabs"] button[data-baseweb="tab"] {
  padding: 0.55rem 1.1rem;
  border-radius: 10px 10px 0 0;
  color: var(--fs-muted);
}
[data-testid="stTabs"] [role="tab"][aria-selected="true"],
[data-testid="stTabs"] button[aria-selected="true"] {
  color: var(--fs-gold-bright);
  background: rgba(227, 179, 83, 0.07);
}
[data-testid="stTabs"] [role="tab"] [data-testid="stMarkdownContainer"] p {
  color: inherit;
}
[data-testid="stTabs"] .react-aria-SelectionIndicator,
[data-testid="stTabs"] [data-baseweb="tab-highlight"] {
  height: 2px;
  background: linear-gradient(90deg, var(--fs-gold-bright), var(--fs-gold));
}

.stButton > button,
[data-testid^="stBaseButton"] {
  border-radius: 11px;
  font-weight: 600;
  transition: transform 150ms ease, box-shadow 150ms ease, border-color 150ms ease;
}
[data-testid="stBaseButton-primary"] {
  border: 0;
  background: linear-gradient(135deg, var(--fs-gold-bright), var(--fs-gold));
  color: #1a1204;
  box-shadow: 0 12px 28px -16px rgba(227, 179, 83, 0.85);
}
[data-testid="stBaseButton-primary"]:hover {
  color: #1a1204;
  transform: translateY(-1px);
  box-shadow: 0 16px 30px -14px rgba(227, 179, 83, 0.9);
}
[data-testid="stBaseButton-secondary"] {
  border: 1px solid var(--fs-line-strong);
  background: rgba(22, 33, 53, 0.6);
  color: var(--fs-text);
}
[data-testid="stBaseButton-secondary"]:hover {
  border-color: rgba(227, 179, 83, 0.45);
  color: var(--fs-gold-bright);
}

[data-testid="stMetric"] {
  padding: 0.8rem 0.95rem;
  border: 1px solid var(--fs-line);
  border-radius: 14px;
  background: linear-gradient(160deg, rgba(22, 33, 53, 0.8), rgba(12, 20, 34, 0.7));
}
[data-testid="stMetricLabel"] p {
  color: var(--fs-muted);
  font-size: 0.72rem !important;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}
[data-testid="stMetricValue"] {
  color: var(--fs-gold-bright);
  font-variant-numeric: tabular-nums;
}
[data-testid="stSidebar"] [data-testid="stMetric"] { padding: 0.6rem 0.55rem; }
[data-testid="stSidebar"] [data-testid="stMetricLabel"] p {
  font-size: 0.6rem !important;
  letter-spacing: 0.04em;
}
[data-testid="stSidebar"] [data-testid="stMetricValue"] { font-size: 1.2rem; }

[data-testid="stExpander"] {
  border: 1px solid var(--fs-line);
  border-radius: 14px;
  background: rgba(17, 26, 43, 0.55);
}
[data-testid="stExpander"] summary { color: var(--fs-text); }
[data-testid="stExpander"] summary:hover { color: var(--fs-gold-bright); }

[data-testid="stVerticalBlockBorderWrapper"] {
  border: 1px solid var(--fs-line) !important;
  border-left: 2px solid rgba(227, 179, 83, 0.65) !important;
  border-radius: 12px !important;
  background: linear-gradient(135deg, rgba(22, 33, 53, 0.62), rgba(12, 20, 34, 0.5));
  box-shadow: none !important;
}
.fs-card__meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.55rem;
  color: #b8c3d6;
  font-size: 0.84rem;
  line-height: 1.5;
}
.fs-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.7rem;
  padding: 0.1rem 0.45rem;
  border: 1px solid rgba(227, 179, 83, 0.35);
  border-radius: 8px;
  background: rgba(227, 179, 83, 0.14);
  color: var(--fs-gold-bright);
  font-size: 0.76rem;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.fs-badge--ice {
  border-color: rgba(143, 183, 217, 0.3);
  background: rgba(143, 183, 217, 0.12);
  color: var(--fs-ice);
}
.fs-score { color: var(--fs-ice); font-variant-numeric: tabular-nums; }
.fs-path { color: #7f8ca3; }
[data-testid="stText"] {
  color: #cbd4e3;
  font-family: var(--fs-font-mono);
  font-size: 0.82rem;
  line-height: 1.6;
}

[data-testid="stChatMessage"] {
  padding: 0.5rem 0.9rem;
  border: 1px solid var(--fs-line);
  border-radius: 16px;
  background: rgba(17, 26, 43, 0.6);
}
[data-testid="stChatInput"] {
  border: 1px solid var(--fs-line-strong);
  border-radius: 14px;
  background: rgba(8, 13, 23, 0.8);
}
[data-testid="stChatInput"]:focus-within {
  border-color: rgba(227, 179, 83, 0.5);
  box-shadow: 0 0 0 1px rgba(227, 179, 83, 0.2);
}
[data-testid="stFileUploaderDropzone"] {
  border: 1px dashed rgba(227, 179, 83, 0.35);
  border-radius: 16px;
  background: rgba(227, 179, 83, 0.035);
}
[data-testid="stAlert"] {
  border: 1px solid var(--fs-line);
  border-left-width: 2px;
  border-radius: 12px;
  background: rgba(17, 26, 43, 0.7);
}
[data-testid="stAlertContainer"] { background: transparent !important; }
[data-testid="stAlert"]:has([data-testid="stAlertContentInfo"]) {
  border-left-color: var(--fs-ice);
}
[data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]) {
  border-left-color: var(--fs-gold);
}
[data-testid="stAlert"]:has([data-testid="stAlertContentError"]) {
  border-left-color: var(--fs-danger);
}
[data-testid="stAlert"]:has([data-testid="stAlertContentSuccess"]) {
  border-left-color: var(--fs-success);
}
[data-testid="stDataFrame"] {
  overflow: hidden;
  border: 1px solid var(--fs-line);
  border-radius: 12px;
}

@media (max-width: 900px) {
  .block-container { padding: 1.6rem 1rem 3rem; }
  .saturn-hero { flex-wrap: wrap; padding: 20px; }
  .saturn-hero__chips { margin-left: 0; justify-content: flex-start; }
}
@media (prefers-reduced-motion: reduce) {
  .stButton > button, [data-testid^="stBaseButton"] { transition: none; }
}
"""


def _inject_brand_css() -> None:
    st.markdown(f"<style>{_BRAND_CSS}</style>", unsafe_allow_html=True)


def _brand_mark_html() -> str:
    if not _MARK_DATA_URI:
        return '<div class="saturn-hero__mark-fallback">🪐</div>'
    return (
        f'<img class="saturn-hero__mark" src="{_MARK_DATA_URI}" '
        'alt="FinRAG Saturn logo mark"/>'
    )


def _render_brand_header() -> None:
    st.markdown(
        f"""
        <section class="saturn-hero">
          {_brand_mark_html()}
          <div class="saturn-hero__copy">
            <div class="saturn-hero__eyebrow">FINANCE · RETRIEVAL · ANSWERS</div>
            <h1 class="saturn-hero__title">FinRAG <span>Saturn</span></h1>
            <p class="saturn-hero__tagline">分层知识 · 多级检索 · 可溯源问答</p>
          </div>
          <div class="saturn-hero__chips">
            <span class="saturn-chip">本地优先</span>
            <span class="saturn-chip">混合检索</span>
            <span class="saturn-chip">引用可溯源</span>
          </div>
        </section>
        """,
        unsafe_allow_html=True,
    )


def _settings_signature(settings: Settings) -> tuple[Any, ...]:
    return (
        str(settings.db_path),
        settings.base_url,
        settings.api_key,
        settings.chat_model,
        settings.embedding_model,
        settings.enable_embeddings,
        settings.embedding_base_url,
        settings.embedding_api_key,
        settings.top_k,
    )


def _get_engine(settings: Settings) -> FinRAGSaturn:
    signature = _settings_signature(settings)
    engine = st.session_state.get("engine")
    if engine is None or st.session_state.get("engine_signature") != signature:
        if engine is not None:
            engine.close()
        engine = FinRAGSaturn(settings)
        st.session_state.engine = engine
        st.session_state.engine_signature = signature
    return engine


def _render_sidebar(defaults: Settings) -> Settings:
    with st.sidebar:
        brand_mark = (
            f'<img src="{_MARK_DATA_URI}" alt="FinRAG Saturn"/>' if _MARK_DATA_URI else ""
        )
        st.markdown(
            '<div class="saturn-sidebar-brand">'
            f"{brand_mark}<span>FinRAG <b>Saturn</b></span></div>",
            unsafe_allow_html=True,
        )
        st.header("模型配置")
        base_url = st.text_input(
            "API Base URL",
            value=defaults.base_url,
            help="OpenAI 兼容地址，例如 https://api.deepseek.com/v1",
        )
        api_key = st.text_input(
            "API Key",
            value=defaults.api_key or "",
            type="password",
            help="仅保存在当前浏览器会话，不写入数据库。",
        )
        chat_model = st.text_input("Chat 模型", value=defaults.chat_model)
        embedding_model = st.text_input("Embedding 模型", value=defaults.embedding_model)
        enable_embeddings = st.checkbox("启用向量检索", value=defaults.enable_embeddings)

        with st.expander("Embedding 独立配置（可选）"):
            embedding_base_url = st.text_input(
                "Embedding Base URL", value=defaults.embedding_base_url or ""
            )
            embedding_api_key = st.text_input(
                "Embedding API Key",
                value=defaults.embedding_api_key or "",
                type="password",
            )

        top_k = st.slider(
            "检索条数 top_k", min_value=1, max_value=20, value=min(defaults.top_k, 20)
        )
        st.divider()
        st.caption(f"数据库：{defaults.db_path}")
        st.caption("未配置 API Key 时仍可导入文档，并使用 BM25 检索。")

    return dataclasses.replace(
        defaults,
        base_url=base_url.strip() or defaults.base_url,
        api_key=api_key.strip() or None,
        chat_model=chat_model.strip() or defaults.chat_model,
        embedding_model=embedding_model.strip() or defaults.embedding_model,
        enable_embeddings=enable_embeddings,
        embedding_base_url=embedding_base_url.strip() or None,
        embedding_api_key=embedding_api_key.strip() or None,
        top_k=top_k,
    )


def _render_sidebar_status(engine: FinRAGSaturn) -> None:
    with st.sidebar:
        st.header("知识库状态")
        try:
            stats = engine.stats()
        except FinRAGError as exc:
            st.error(f"无法读取知识库：{exc}")
            return
        first, second, third = st.columns(3)
        first.metric("文档", stats["documents"])
        second.metric("文本块", stats["chunks"])
        third.metric("向量", stats["embeddings"])
        if not engine.chat_configured:
            st.warning("未配置聊天模型：可以导入文档和仅检索，问答不可用。")
        if not engine.embeddings_available:
            st.info("向量检索未启用：当前使用 BM25 关键字检索。")


def _source_label(
    *,
    title: str,
    source_path: str,
    page: int | None = None,
    sheet: str | None = None,
    row_start: int | None = None,
) -> str:
    parts = [title or source_path]
    if page is not None:
        parts.append(f"第 {page} 页")
    if sheet:
        parts.append(f"工作表 {sheet}")
    if row_start is not None:
        parts.append(f"第 {row_start} 行")
    if source_path and source_path not in parts:
        parts.append(source_path)
    return " · ".join(parts)


def _render_citation(citation: Citation) -> None:
    label = html.escape(
        _source_label(
            title=citation.title,
            source_path=citation.source_path,
            page=citation.page,
            sheet=citation.sheet,
            row_start=citation.row_start,
        )
    )
    with st.container(border=True):
        st.markdown(
            '<div class="fs-card__meta">'
            f'<span class="fs-badge">[{citation.number}]</span>'
            f"<span>{label}</span></div>",
            unsafe_allow_html=True,
        )
        st.text(citation.snippet)


def _render_hit(hit: SearchHit) -> None:
    label = html.escape(
        _source_label(
            title=hit.title,
            source_path=hit.source_path,
            page=hit.page,
            sheet=hit.sheet,
            row_start=hit.row_start,
        )
    )
    with st.container(border=True):
        st.markdown(
            '<div class="fs-card__meta">'
            f'<span class="fs-badge fs-badge--ice">#{hit.rank}</span>'
            f'<span class="fs-score">相似度 {hit.score:.4f}</span>'
            f'<span class="fs-path">{label}</span></div>',
            unsafe_allow_html=True,
        )
        st.text(hit.text)


def _render_answer_body(answer: Answer) -> None:
    st.markdown(answer.text)
    if answer.citations:
        with st.expander(f"引用来源（{len(answer.citations)}）"):
            for citation in answer.citations:
                _render_citation(citation)
    if answer.hits:
        with st.expander(f"检索片段（{len(answer.hits)}）"):
            for hit in answer.hits:
                _render_hit(hit)


def _render_documents(engine: FinRAGSaturn) -> None:
    documents: list[Document] = engine.list_documents()
    if not documents:
        st.info("知识库为空，请先导入文档。")
        return

    rows = [
        {
            "ID": document.id,
            "标题": document.title,
            "类型": document.file_type,
            "文本块": document.chunk_count,
            "大小 (KB)": round(document.size_bytes / 1024, 1),
            "更新时间": document.updated_at,
            "来源": document.source_path,
        }
        for document in documents
    ]
    st.dataframe(rows, use_container_width=True, hide_index=True)

    labels = {
        f"{document.id} — {document.title or document.source_path}": document.id
        for document in documents
    }
    selected = st.selectbox("选择要删除的文档", options=list(labels))
    confirmed = st.checkbox("确认删除选中文档及其索引")
    if st.button("删除", disabled=not confirmed):
        if engine.delete_document(labels[selected]):
            st.success("已删除")
            st.rerun()
        else:
            st.warning("文档不存在或已被删除")


def _render_knowledge_base_tab(engine: FinRAGSaturn) -> None:
    st.subheader("导入文档")
    accepted = [extension.lstrip(".") for extension in supported_extensions()]
    uploads = st.file_uploader(
        "支持 PDF、Markdown、TXT、DOCX、Excel、CSV",
        type=accepted,
        accept_multiple_files=True,
    )
    if uploads and st.button("导入选中文档", type="primary"):
        progress = st.progress(0.0)
        for index, upload in enumerate(uploads, start=1):
            try:
                document = engine.add_bytes(upload.getvalue(), upload.name)
                st.success(
                    f"{upload.name}：已导入，共 {document.chunk_count} 个文本块"
                )
            except FinRAGError as exc:
                st.error(f"{upload.name}：{exc}")
            progress.progress(index / len(uploads))
        progress.empty()

    st.divider()
    st.subheader("已入库文档")
    try:
        _render_documents(engine)
    except FinRAGError as exc:
        st.error(f"读取文档列表失败：{exc}")


def _render_retrieval_only(engine: FinRAGSaturn) -> None:
    with st.expander("仅检索（不需要聊天模型）"):
        query = st.text_input("检索词", key="retrieval_query")
        if st.button("检索", key="retrieval_button") and query.strip():
            try:
                hits = engine.search(query)
            except (FinRAGError, ValueError) as exc:
                st.error(str(exc))
                return
            if not hits:
                st.info("没有找到相关片段。")
            for hit in hits:
                _render_hit(hit)


def _render_qa_tab(engine: FinRAGSaturn) -> None:
    st.subheader("知识库问答")
    _render_retrieval_only(engine)

    if "messages" not in st.session_state:
        st.session_state.messages = []

    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            if message["role"] == "assistant":
                answer = message.get("answer")
                if isinstance(answer, Answer):
                    _render_answer_body(answer)
                else:
                    st.markdown(message["content"])
            else:
                st.markdown(message["content"])

    if st.button("清空对话"):
        st.session_state.messages = []
        st.rerun()

    if not engine.chat_configured:
        st.info("配置聊天模型和 API Key 后即可进行问答。")
        return

    prompt = st.chat_input("例如：公司 2024 年营业收入是多少？")
    if not prompt:
        return

    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    try:
        with st.spinner("检索并生成回答…"):
            answer = engine.ask(prompt, top_k=engine.settings.top_k)
    except FinRAGError as exc:
        st.error(f"问答失败：{exc}")
        return

    with st.chat_message("assistant"):
        _render_answer_body(answer)
    st.session_state.messages.append(
        {"role": "assistant", "content": answer.text, "answer": answer}
    )


def main() -> None:
    _inject_brand_css()
    _render_brand_header()

    try:
        defaults = Settings.from_env()
    except FinRAGError as exc:
        st.error(f"环境变量配置错误：{exc}")
        st.stop()

    try:
        settings = _render_sidebar(defaults)
        engine = _get_engine(settings)
    except FinRAGError as exc:
        st.error(f"初始化失败：{exc}")
        st.stop()

    _render_sidebar_status(engine)
    knowledge_tab, qa_tab = st.tabs(["知识库", "问答"])
    with knowledge_tab:
        _render_knowledge_base_tab(engine)
    with qa_tab:
        _render_qa_tab(engine)


main()
