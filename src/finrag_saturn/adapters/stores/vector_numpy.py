"""numpy 暴力向量索引（F-03/F-04）：L2 归一化 + 余弦检索，万级~十万级可承载。

TQ-4 确认既定向量库后，按同一检索接口替换为 Milvus/ES/PG 适配器。
"""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from finrag_saturn.core.exceptions import ProviderError


def _normalize(vector: Sequence[float]) -> np.ndarray:
    arr = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    return arr / norm if norm > 0 else arr


class NumpyVectorIndex:
    """内存向量索引：增删后惰性重建矩阵。"""

    def __init__(self) -> None:
        self._ids: list[str] = []
        self._vectors: dict[str, np.ndarray] = {}
        self._matrix: np.ndarray | None = None
        self._dirty = True

    def __len__(self) -> int:
        return len(self._ids)

    def add(self, chunk_id: str, vector: Sequence[float]) -> None:
        if chunk_id not in self._vectors:
            self._ids.append(chunk_id)
        self._vectors[chunk_id] = _normalize(vector)
        self._dirty = True

    def remove(self, chunk_ids: Sequence[str]) -> None:
        for chunk_id in chunk_ids:
            if self._vectors.pop(chunk_id, None) is not None:
                self._dirty = True
        if self._dirty:
            self._ids = [cid for cid in self._ids if cid in self._vectors]

    def clear(self) -> None:
        self._ids.clear()
        self._vectors.clear()
        self._matrix = None
        self._dirty = True

    def _ensure_matrix(self) -> np.ndarray:
        if self._matrix is None or self._dirty:
            if not self._ids:
                self._matrix = np.zeros((0, 0), dtype=np.float32)
            else:
                self._matrix = np.vstack([self._vectors[cid] for cid in self._ids])
            self._dirty = False
        return self._matrix

    def search(
        self,
        query_vector: Sequence[float],
        *,
        top_k: int,
        allowed: set[str] | None = None,
    ) -> list[tuple[str, float]]:
        """返回 (chunk_id, 余弦分) 降序；allowed 为 None 表示不限制。"""
        if not self._ids or top_k <= 0:
            return []
        if allowed is not None and not allowed:
            return []
        matrix = self._ensure_matrix()
        query = _normalize(query_vector)
        if query.shape[0] != matrix.shape[1]:
            raise ProviderError(
                f"查询向量维度 {query.shape[0]} 与索引维度 {matrix.shape[1]} 不一致"
            )
        scores = matrix @ query
        if allowed is not None:
            mask = np.fromiter(
                (cid in allowed for cid in self._ids), dtype=bool, count=len(self._ids)
            )
            scores = np.where(mask, scores, -np.inf)

        k = min(top_k, len(self._ids))
        top_idx = np.argpartition(-scores, k - 1)[:k]
        ranked = sorted(
            ((self._ids[i], float(scores[i])) for i in top_idx),
            key=lambda item: -item[1],
        )
        return [(cid, score) for cid, score in ranked if score > -np.inf]
