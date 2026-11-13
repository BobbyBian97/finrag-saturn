"""引用卡片组件（F-06）：答案 [n] 标注 ↔ 来源列表，一键核验（NF-09）。"""
from __future__ import annotations

from collections.abc import Sequence

import streamlit as st

from finrag_saturn.types import Citation


def render_citations(citations: Sequence[Citation]) -> None:
    """渲染引用卡片列表（编号与答案 [n] 严格一致）。"""
    if not citations:
        return
    st.markdown("**引用来源**")
    for index, citation in enumerate(citations, start=1):
        parts = [f"[{index}] {citation.title}"]
        if citation.page:
            parts.append(f"第 {citation.page} 页")
        if citation.section:
            parts.append(citation.section)
        with st.expander(" · ".join(parts)):
            st.caption(f"文档 ID：{citation.doc_id}")
            st.write(citation.snippet or "（无摘要）")
