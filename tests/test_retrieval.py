"""检索链路（F-03/F-04/F-05）：BM25、向量、RRF 融合与权限前置过滤。"""
from __future__ import annotations

import pytest

from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.adapters.stores.vector_numpy import NumpyVectorIndex
from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.retrieval.bm25 import Bm25Index, tokenize
from finrag_saturn.core.retrieval.fusion import rrf_fuse
from finrag_saturn.core.retrieval.hybrid import HybridRetriever
from finrag_saturn.core.retrieval.rerank import RerankStage
from finrag_saturn.types import (
    AccessFilter,
    Chunk,
    DataLevel,
    Document,
    RetrievalHit,
)

_ALL_ACCESS = AccessFilter(
    allowed_corpuses=frozenset({"*"}), allowed_levels=frozenset(DataLevel)
)


def _hit(chunk_id: str, score: float) -> RetrievalHit:
    return RetrievalHit(chunk=Chunk(id=chunk_id, doc_id="d", seq=0, text=chunk_id), score=score)


def _chunk(chunk_id: str, doc_id: str, text: str) -> Chunk:
    return Chunk(id=chunk_id, doc_id=doc_id, seq=0, text=text)


def test_tokenize_keeps_numbers_and_bigrams() -> None:
    tokens = tokenize("营业收入12.5亿元，同比+20%")
    assert "营业" in tokens and "收入" in tokens
    assert "12.5" in tokens and "20%" in tokens


def test_bm25_ranking_and_allowed_filter() -> None:
    index = Bm25Index()
    index.add("a", "公司营业收入12.5亿元，同比增长20%")
    index.add("b", "公司净利润3.2亿元")
    index.add("c", "无关的行业新闻")

    ranked = index.search("营业收入增长", top_k=3)
    assert ranked and ranked[0][0] == "a"
    assert all(chunk_id in {"a", "b", "c"} for chunk_id, _ in ranked)

    filtered = index.search("亿元", top_k=3, allowed={"b"})
    assert [chunk_id for chunk_id, _ in filtered] == ["b"]
    assert index.search("亿元", top_k=3, allowed=set()) == []

    index.remove("a")
    assert len(index) == 2


def test_rrf_fusion_prefers_multi_route_hits() -> None:
    fused = rrf_fuse([[_hit("a", 9.0), _hit("b", 8.0)], [_hit("b", 0.9), _hit("c", 0.8)]])
    assert [hit.chunk.id for hit in fused] == ["b", "a", "c"]
    assert all(hit.route == "fusion" for hit in fused)
    assert rrf_fuse([[], []]) == []


def test_hybrid_retriever_single_and_dual_route() -> None:
    class _Fixed:
        def __init__(self, hits):
            self.hits = hits

        def retrieve(self, query, *, top_k, access):
            return self.hits[:top_k]

    single = HybridRetriever(bm25=_Fixed([_hit("a", 1.0), _hit("b", 0.5)]), candidate_k=10)
    assert [hit.chunk.id for hit in single.retrieve("q", top_k=1, access=_ALL_ACCESS)] == ["a"]

    dual = HybridRetriever(
        bm25=_Fixed([_hit("a", 1.0), _hit("b", 0.5)]),
        vector=_Fixed([_hit("b", 0.9)]),
    )
    fused = dual.retrieve("q", top_k=5, access=_ALL_ACCESS)
    assert fused[0].chunk.id == "b"


def test_numpy_vector_index() -> None:
    index = NumpyVectorIndex()
    index.add("a", [1.0, 0.0])
    index.add("b", [0.0, 1.0])
    assert index.search([1.0, 0.0], top_k=2)[0][0] == "a"
    assert [cid for cid, _ in index.search([1.0, 0.0], top_k=2, allowed={"b"})] == ["b"]
    with pytest.raises(ProviderError):
        index.search([1.0, 0.0, 0.0], top_k=1)
    index.remove(["a"])
    assert len(index) == 1


def _seed_index(tmp_path) -> tuple[HybridIndex, SqliteStore]:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    for doc_id, corpus in (("d1", "research"), ("d2", "secret")):
        store.save_document(
            Document(
                id=doc_id,
                corpus_id=corpus,
                title=f"文档{doc_id}",
                source_uri=f"{doc_id}.txt",
                format="txt",
                data_level=DataLevel.INTERNAL,
            )
        )
    index = HybridIndex(store=store)
    index.upsert(
        [
            _chunk("d1-0000", "d1", "星环科技营业收入12.5亿元，同比增长20%"),
            _chunk("d2-0000", "d2", "内部敏感数据：营业收入8亿元"),
        ]
    )
    return index, store


def test_hybrid_index_access_filter(tmp_path) -> None:
    index, store = _seed_index(tmp_path)
    hits = index.search_bm25("营业收入", top_k=5, access=_ALL_ACCESS)
    assert {hit.chunk.id for hit in hits} == {"d1-0000", "d2-0000"}

    research_only = AccessFilter(
        allowed_corpuses=frozenset({"research"}),
        allowed_levels=frozenset({DataLevel.INTERNAL}),
    )
    hits = index.search_bm25("营业收入", top_k=5, access=research_only)
    assert [hit.chunk.id for hit in hits] == ["d1-0000"]
    assert index.search_bm25("营业收入", top_k=5, access=AccessFilter()) == []

    index.delete_document("d1")
    assert index.search_bm25("营业收入", top_k=5, access=research_only) == []
    assert store.count_chunks("research") == 0
    store.close()


def test_hybrid_index_rebuild_reloads_from_store(tmp_path) -> None:
    index, store = _seed_index(tmp_path)
    stats = index.rebuild("*")
    assert stats.chunk_count == 2
    assert len(index.search_bm25("净利润", top_k=5, access=_ALL_ACCESS)) == 0
    assert len(index.search_bm25("营业收入", top_k=5, access=_ALL_ACCESS)) == 2
    store.close()


def test_rerank_stage_with_provider() -> None:
    class _Provider:
        def rerank(self, query, documents, *, top_k):
            return [0.1, 0.9]

    hits = [_hit("a", 1.0), _hit("b", 0.5)]
    reranked = RerankStage(_Provider()).rerank("q", hits, top_k=1)
    assert [hit.chunk.id for hit in reranked] == ["b"]
    assert reranked[0].route == "rerank"
