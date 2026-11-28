"""引用卡片组件（F-06）：答案 [n] 标注 ↔ 来源列表，一键核验（NF-09）。

设计要点：
- 编号从 1 开始，与答案中的 ``[n]`` 严格一一对应；
- 左侧 2px 金色竖线 + 低对比渐变卡片，编号为金色等宽徽章；
- 页码/章节为次级信息，原文等宽完整展示（保留换行、可复制），不截断；
- 无引用时不渲染任何空壳。
"""
from __future__ import annotations

import html
from collections.abc import Sequence

import streamlit as st

from finrag_saturn.config import Settings
from finrag_saturn.types import Citation
from finrag_saturn.ui.api_client import api_error_message, api_request


def _position_html(citation: Citation) -> str:
    parts: list[str] = []
    if citation.page:
        parts.append(f'<span class="fs-cite__pos">第 <b>{citation.page}</b> 页</span>')
    if citation.section:
        parts.append(
            f'<span class="fs-cite__pos">{html.escape(str(citation.section))}</span>'
        )
    return "".join(parts)


def _render_citation(
    index: int,
    citation: Citation,
    key_prefix: str,
    *,
    settings: Settings | None = None,
    token: str | None = None,
) -> None:
    title = html.escape(str(citation.title or "未命名来源"))
    with st.container(key=f"{key_prefix}-{index}"):
        st.markdown(
            '<div class="fs-cite__meta">'
            f'<span class="fs-cite__badge">[{index}]</span>'
            f'<span class="fs-cite__title">{title}</span>'
            f"{_position_html(citation)}"
            "</div>",
            unsafe_allow_html=True,
        )
        with st.expander("原文片段", expanded=False):
            if citation.doc_id:
                st.markdown(
                    f'<div class="fs-cite__doc">文档 ID · '
                    f"{html.escape(str(citation.doc_id))}</div>",
                    unsafe_allow_html=True,
                )
            if citation.snippet:
                st.code(citation.snippet, language=None, wrap_lines=True)
            else:
                st.caption("该来源未提供原文片段。")
            # 原文预览：引用自带 chunk_id 时按需拉取完整切片（不预加载）。
            if citation.chunk_id and settings is not None:
                # key 必须含 chunk_id：同一消息序号/引用序号在不同会话中会
                # 指向不同切片，否则切换会话后会展示上一会话缓存的原文。
                preview_key = f"{key_prefix}-{citation.chunk_id}-preview"
                if st.button("加载完整原文", key=f"{preview_key}-btn"):
                    status, payload = api_request(
                        settings,
                        "GET",
                        f"/api/v1/documents/{citation.doc_id}/chunks/"
                        f"{citation.chunk_id}",
                        token=token,
                    )
                    if status == 200 and isinstance(payload, dict):
                        st.session_state[preview_key] = payload
                    else:
                        st.error(api_error_message(payload))
                preview = st.session_state.get(preview_key)
                if (
                    isinstance(preview, dict)
                    and preview.get("chunk_id") == citation.chunk_id
                    and preview.get("doc_id") == citation.doc_id
                    and preview.get("text")
                ):
                    st.caption(
                        f"完整切片 · seq={preview.get('seq')} · "
                        f"page={preview.get('page')}"
                    )
                    st.code(str(preview["text"]), language=None, wrap_lines=True)


def render_citations(
    citations: Sequence[Citation],
    *,
    key_prefix: str = "fs-cite",
    settings: Settings | None = None,
    token: str | None = None,
) -> None:
    """渲染引用卡片列表（编号与答案 ``[n]`` 严格一致）。

    ``key_prefix`` 需在同一页面内唯一（问答端按消息序号传入），
    以满足 Streamlit 对容器 key 的唯一性要求。
    """
    items = list(citations)
    if not items:
        return
    st.markdown(
        '<div class="fs-cite-section">'
        '<span class="fs-cite-section__label">引用来源</span>'
        f'<span class="fs-cite-section__hint">{len(items)} 条 · '
        "与答案中的 [n] 一一对应</span>"
        "</div>",
        unsafe_allow_html=True,
    )
    for index, citation in enumerate(items, start=1):
        _render_citation(
            index,
            citation,
            key_prefix,
            settings=settings,
            token=token,
        )
