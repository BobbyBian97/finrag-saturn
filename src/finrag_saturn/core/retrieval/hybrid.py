"""混合检索（F-04）：BM25 + 向量双路召回，RRF 融合，权限前置过滤。"""
from __future__ import annotations

from finrag_saturn.core.protocols import Retriever
from finrag_saturn.types import AccessFilter, RetrievalHit


class HybridRetriever:
    """双路混合检索器。M2（问答纵切）里程碑实现。"""

    def __init__(self, *, bm25: Retriever, vector: Retriever, rrf_k: int = 60) -> None:
        self.bm25 = bm25
        self.vector = vector
        self.rrf_k = rrf_k

    def retrieve(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
