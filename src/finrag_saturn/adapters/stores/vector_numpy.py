"""numpy 暴力向量索引（F-03/F-04）：万级~十万级切片可承载。

TQ-4 确认既定向量库后，按 Indexer/检索 Protocol 替换为 Milvus/ES/PG 适配器。
"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.core.protocols import Indexer
from finrag_saturn.types import AccessFilter, Chunk, IndexStats


class NumpyVectorIndex(Indexer):
    def __init__(self, *, dim: int = 1536) -> None:
        self.dim = dim

    def upsert(self, chunks: Sequence[Chunk]) -> IndexStats:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    def delete_document(self, document_id: str) -> None:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    def rebuild(self, corpus_id: str) -> IndexStats:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    def search(
        self, query_vector: Sequence[float], *, top_k: int, access: AccessFilter
    ) -> list[tuple[str, float]]:
        """按向量返回 (chunk_id, score)。M2 实现。"""
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
