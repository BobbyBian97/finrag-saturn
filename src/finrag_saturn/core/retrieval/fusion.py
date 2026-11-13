"""分数融合（F-04）：RRF 倒数排名融合。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.types import RetrievalHit


def rrf_fuse(
    result_lists: Sequence[Sequence[RetrievalHit]], *, rrf_k: int = 60
) -> list[RetrievalHit]:
    """对多路召回结果做 RRF 融合，按融合分降序返回。

    融合分 = Σ 1 / (rrf_k + rank_i)；同一 chunk 在多路命中则累加。
    """
    k = max(rrf_k, 1)
    scores: dict[str, float] = {}
    first_hit: dict[str, RetrievalHit] = {}
    for results in result_lists:
        for rank, hit in enumerate(results, start=1):
            chunk_id = hit.chunk.id
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
            first_hit.setdefault(chunk_id, hit)

    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [
        RetrievalHit(chunk=first_hit[chunk_id].chunk, score=score, route="fusion")
        for chunk_id, score in ordered
    ]
