"""引用构建（F-06）：由命中切片生成 Citation 列表。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.types import Citation, RetrievalHit


class CitationBuilder:
    """引用构建器。M2 实现。"""

    def build(self, hits: Sequence[RetrievalHit]) -> list[Citation]:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
