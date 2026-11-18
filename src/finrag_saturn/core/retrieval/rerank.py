"""重排序（F-05）：可配置启用，关闭时直通。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.protocols import Reranker, RerankProvider
from finrag_saturn.types import RetrievalHit


class RerankStage(Reranker):
    """精排阶段：包装 RerankProvider；未启用时直通（按融合序截断）。"""

    def __init__(self, provider: RerankProvider | None = None) -> None:
        self.provider = provider

    def rerank(
        self, query: str, hits: Sequence[RetrievalHit], *, top_k: int
    ) -> list[RetrievalHit]:
        if not hits:
            return []
        if self.provider is None:
            return list(hits)[:top_k]

        scores = self.provider.rerank(
            query, [hit.chunk.text for hit in hits], top_k=len(hits)
        )
        if len(scores) != len(hits):
            raise ProviderError(f"Rerank 返回数量不符：{len(scores)} != {len(hits)}")
        ordered = sorted(zip(hits, scores), key=lambda item: -item[1])[:top_k]
        # rerank 分即最新原始分（方案 5.1 T0-2：rerank 开启时 score 为 rerank
        # 分、零改造），同时覆盖 raw_score/raw_route，供拒答阈值判定。
        return [
            RetrievalHit(
                chunk=hit.chunk,
                score=float(score),
                route="rerank",
                raw_score=float(score),
                raw_route="rerank",
            )
            for hit, score in ordered
        ]
