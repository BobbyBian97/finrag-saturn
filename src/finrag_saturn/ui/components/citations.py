"""引用卡片组件（F-06）：答案 [n] 标注 ↔ 来源列表，一键核验（NF-09）。M2 实现。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.types import Citation


def render_citations(citations: Sequence[Citation]) -> None:
    """渲染引用卡片列表。"""
    raise NotImplementedError("M2 问答纵切实现")
