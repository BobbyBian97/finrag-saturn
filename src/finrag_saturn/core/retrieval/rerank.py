"""重排序（F-05）：可配置启用，关闭时直通。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.core.protocols import RerankProvider
from finrag_saturn.types import RetrievalHit


class RerankStage:
    """精排阶段：包装 RerankProvider；未启用时直通。M2 实现。"""

    def __init__(self, provider: RerankProvider | None = None) -> None:
        self.provider = provider

    def rerank(
        self, query: str, hits: Sequence[RetrievalHit], *, top_k: int
    ) -> list[RetrievalHit]:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
