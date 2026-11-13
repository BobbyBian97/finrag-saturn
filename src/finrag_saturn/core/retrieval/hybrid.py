"""混合检索（F-04）：BM25 + 向量双路召回，RRF 融合，权限前置过滤。"""
from __future__ import annotations

from finrag_saturn.core.protocols import Retriever
from finrag_saturn.core.retrieval.fusion import rrf_fuse
from finrag_saturn.types import AccessFilter, RetrievalHit


class HybridRetriever(Retriever):
    """双路混合检索器；向量路可为空（Embedding 关闭时退化为 BM25）。"""

    def __init__(
        self,
        *,
        bm25: Retriever,
        vector: Retriever | None = None,
        rrf_k: int = 60,
        candidate_k: int = 30,
    ) -> None:
        self.bm25 = bm25
        self.vector = vector
        self.rrf_k = rrf_k
        self.candidate_k = candidate_k

    def retrieve(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        candidate = max(top_k, self.candidate_k)
        result_lists: list[list[RetrievalHit]] = [
            self.bm25.retrieve(query, top_k=candidate, access=access)
        ]
        if self.vector is not None:
            result_lists.append(self.vector.retrieve(query, top_k=candidate, access=access))

        if len(result_lists) == 1:
            return result_lists[0][:top_k]
        return rrf_fuse(result_lists, rrf_k=self.rrf_k)[:top_k]
