"""分数融合（F-04）：RRF 倒数排名融合。

融合分覆盖原始分（T0-2），rrf_fuse 负责把各路命中携带的原始检索分
（raw_score/raw_route）择优传递到融合结果，供拒答阈值判定使用。
"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.types import RetrievalHit


def rrf_fuse(
    result_lists: Sequence[Sequence[RetrievalHit]], *, rrf_k: int = 60
) -> list[RetrievalHit]:
    """对多路召回结果做 RRF 融合，按融合分降序返回。

    融合分 = Σ 1 / (rrf_k + rank_i)；同一 chunk 在多路命中则累加。

    原始分传递（T0-2 方案 A）：同一 chunk 在多路命中时保留各路中最大的
    raw_score（通常即向量路余弦分；BM25 命中不带 raw_route，天然不参与）；
    纯 BM25 命中的 raw_score 保持 None。融合分只用于排序，不用于拒答阈值。
    """
    k = max(rrf_k, 1)
    scores: dict[str, float] = {}
    first_hit: dict[str, RetrievalHit] = {}
    raw_best: dict[str, tuple[float, str]] = {}
    for results in result_lists:
        for rank, hit in enumerate(results, start=1):
            chunk_id = hit.chunk.id
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
            first_hit.setdefault(chunk_id, hit)
            if hit.raw_route and hit.raw_score is not None:
                current = raw_best.get(chunk_id)
                if current is None or hit.raw_score > current[0]:
                    raw_best[chunk_id] = (hit.raw_score, hit.raw_route)

    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    fused: list[RetrievalHit] = []
    for chunk_id, score in ordered:
        raw = raw_best.get(chunk_id)
        fused.append(
            RetrievalHit(
                chunk=first_hit[chunk_id].chunk,
                score=score,
                route="fusion",
                raw_score=raw[0] if raw is not None else None,
                raw_route=raw[1] if raw is not None else "",
            )
        )
    return fused
