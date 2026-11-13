"""原文预览组件（F-13）：PDF 定位与关键词高亮。二期实现。

一期保持占位：给出中性说明，不抛异常，避免页面中断。
"""
from __future__ import annotations

import streamlit as st


def render_source_preview(doc_id: str, page: int | None = None) -> None:
    """渲染原文预览占位（含高亮能力留待二期）。"""
    target = doc_id or "未知文档"
    if page:
        target = f"{target} · 第 {page} 页"
    st.info(
        f"原文预览（{target}）将在二期提供；"
        "当前可在引用卡片的「原文片段」中查看完整原文。"
    )
