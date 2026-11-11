"""拒答机制（F-08）：三条件判定——检索为空 / 融合分低于阈值 / 生成端无依据。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.types import RetrievalHit


class RefusalPolicy:
    """拒答判定。返回 (是否拒答, 原因码)。M2 实现。"""

    def __init__(self, min_score: float = 0.0) -> None:
        self.min_score = min_score

    def should_refuse(
        self, question: str, hits: Sequence[RetrievalHit]
    ) -> tuple[bool, str]:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
