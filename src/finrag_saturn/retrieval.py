"""Dense retrieval and reciprocal rank fusion."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

import numpy as np

from .storage import Storage


def dense_search(
    storage: Storage,
    query_vector: Sequence[float],
    *,
    model: str,
    limit: int,
) -> list[tuple[int, float]]:
    """Cosine similarity search over stored normalized vectors."""
    if limit <= 0:
        return []

    embeddings = storage.load_embeddings(model)
    if not embeddings:
        return []

    query = np.asarray(query_vector, dtype=np.float64)
    if query.ndim != 1 or query.size == 0:
        raise ValueError("查询向量必须是一维非空数组")
    if not np.all(np.isfinite(query)):
        raise ValueError("查询向量包含 NaN 或无穷大")
    norm = float(np.linalg.norm(query))
    if norm == 0.0:
        return []
    query = query / norm

    scores: list[tuple[int, float]] = []
    for chunk_id, vector in embeddings.items():
        if vector.shape != query.shape:
            continue
        score = float(np.dot(vector, query))
        if np.isfinite(score):
            scores.append((chunk_id, score))

    scores.sort(key=lambda item: (-item[1], item[0]))
    return scores[:limit]


def rrf_fuse(
    ranked_lists: Sequence[Sequence[tuple[int, float]]],
    *,
    rrf_k: int = 60,
    limit: int,
) -> list[tuple[int, float]]:
    """Fuse ranked lists with reciprocal rank fusion."""
    if limit <= 0:
        return []
    if rrf_k < 1:
        raise ValueError("rrf_k 必须大于 0")

    scores: dict[int, float] = defaultdict(float)
    for ranked in ranked_lists:
        for rank, (chunk_id, _score) in enumerate(ranked, start=1):
            scores[chunk_id] += 1.0 / (rrf_k + rank)

    fused = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    return fused[:limit]
