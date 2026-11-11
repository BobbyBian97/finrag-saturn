"""分数融合（F-04）：RRF 倒数排名融合。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.types import RetrievalHit


def rrf_fuse(
    result_lists: Sequence[Sequence[RetrievalHit]], *, rrf_k: int = 60
) -> list[RetrievalHit]:
    """对多路召回结果做 RRF 融合，按融合分降序返回。M2 实现。"""
    raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
