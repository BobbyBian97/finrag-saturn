"""T0-2 拒答校准单测：原始检索分（raw_score）全链传递与阈值口径。

覆盖方案 5.1 T0-2 方案 A 的关键不变量：
- rrf_fuse 传递向量路原始余弦分（双路命中保留、纯 BM25 置空）；
- rerank 启用时覆盖 raw_score/raw_route；
- RefusalPolicy 只认 raw_route in {"vector","rerank"} 的 raw_score，
  绝不使用融合分（含"融合分远低于阈值但原始分达标不拒答"的反例）；
- 回退态（全部 hit 无 raw_score）不做分数拒答。
"""
from __future__ import annotations

import numpy as np

from finrag_saturn.adapters.stores.hybrid_index import (
    Bm25Retriever,
    HybridIndex,
    VectorRetriever,
)
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.generation.refusal import (
    REASON_LOW_SCORE,
    RefusalPolicy,
)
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


class _UnitEmbedder:
    """确定性 embedder：每个文本映射为单位基向量，便于手算余弦分。"""

    def __init__(self) -> None:
        self._cache: dict[str, list[float]] = {}

    def _vector(self, text: str) -> list[float]:
        if text not in self._cache:
            base = np.zeros(4, dtype=np.float32)
            base[len(self._cache) % 4] = 1.0
            self._cache[text] = base.tolist()
        return self._cache[text]

    def embed_documents(self, texts):
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


def _hit(chunk_id: str, score: float, route: str) -> RetrievalHit:
    return RetrievalHit(
        chunk=Chunk(id=chunk_id, doc_id="d", seq=0, text=chunk_id),
        score=score,
        route=route,
    )


def _vec_hit(chunk_id: str, score: float) -> RetrievalHit:
    hit = _hit(chunk_id, score, "vector")
    hit.raw_score = score
    hit.raw_route = "vector"
    return hit


# ---- rrf_fuse 原始分传递 ----


def test_rrf_fuse_keeps_vector_raw_score_on_dual_route_hit() -> None:
    fused = rrf_fuse(
        [
            [_hit("a", 9.0, "bm25"), _hit("b", 8.0, "bm25")],
            [_vec_hit("b", 0.42), _vec_hit("c", 0.31)],
        ]
    )
    by_id = {hit.chunk.id: hit for hit in fused}
    # 双路命中的 b：融合分是 RRF 分，raw_score 保留向量余弦分。
    assert by_id["b"].raw_score == 0.42
    assert by_id["b"].raw_route == "vector"
    assert by_id["b"].score != by_id["b"].raw_score
    # 纯向量命中 c 同样携带原始分。
    assert by_id["c"].raw_score == 0.31
    assert by_id["c"].raw_route == "vector"
    # 纯 BM25 命中 a：原始分无界不参与，raw_score 保持 None。
    assert by_id["a"].raw_score is None
    assert by_id["a"].raw_route == ""


def test_rrf_fuse_keeps_max_raw_score_across_duplicate_routes() -> None:
    # 同一 chunk 在两路都以 vector 身份命中时取最大原始分。
    fused = rrf_fuse(
        [[_vec_hit("a", 0.30), _vec_hit("b", 0.90)], [_vec_hit("a", 0.55)]]
    )
    by_id = {hit.chunk.id: hit for hit in fused}
    assert by_id["a"].raw_score == 0.55
    assert by_id["b"].raw_score == 0.90


def test_rrf_fuse_pure_bm25_keeps_raw_none() -> None:
    fused = rrf_fuse([[_hit("a", 12.5, "bm25"), _hit("b", 9.0, "bm25")]])
    assert all(hit.raw_score is None for hit in fused)
    assert all(hit.raw_route == "" for hit in fused)


def test_rrf_fuse_preserves_legacy_construction() -> None:
    # 既有构造（无 raw 字段）经融合后 route 仍为 fusion，排序不变。
    fused = rrf_fuse([[_hit("a", 9.0, "bm25")], [_hit("a", 0.9, "vector")]])
    assert fused[0].chunk.id == "a"
    assert fused[0].route == "fusion"


# ---- HybridIndex 真实组件：vector 路写余弦、bm25 路不写 ----


def _seed_hybrid_index(tmp_path, *, with_embedder: bool):
    store = SqliteStore(str(tmp_path / "finrag.db"))
    store.save_document(
        Document(
            id="d1",
            corpus_id="research",
            title="测试文档",
            source_uri="d1.txt",
            format="txt",
            data_level=DataLevel.INTERNAL,
        )
    )
    embedder = _UnitEmbedder() if with_embedder else None
    index = HybridIndex(store=store, embedder=embedder)
    index.upsert(
        [
            Chunk(id="d1-0000", doc_id="d1", seq=0, text="营业收入十二亿五千万"),
            Chunk(id="d1-0001", doc_id="d1", seq=1, text="净利润三亿二千万"),
        ]
    )
    return index, store, embedder


def test_hybrid_index_vector_hits_carry_raw_cosine(tmp_path) -> None:
    index, store, _ = _seed_hybrid_index(tmp_path, with_embedder=True)
    query_text = "营业收入十二亿五千万"
    query_vector = _UnitEmbedder()._vector(query_text)
    hits = index.search_vector(query_vector, top_k=2, access=_ALL_ACCESS)
    assert hits
    for hit in hits:
        assert hit.route == "vector"
        assert hit.raw_route == "vector"
        assert hit.raw_score == hit.score
        assert -1.0 <= hit.raw_score <= 1.0
    # 与自身完全相同的文本余弦分应为 1.0。
    top = max(hits, key=lambda h: h.raw_score or -2.0)
    assert abs((top.raw_score or 0.0) - 1.0) < 1e-6
    store.close()


def test_hybrid_index_bm25_hits_have_no_raw_score(tmp_path) -> None:
    index, store, _ = _seed_hybrid_index(tmp_path, with_embedder=False)
    hits = index.search_bm25("营业收入", top_k=5, access=_ALL_ACCESS)
    assert hits
    for hit in hits:
        assert hit.route == "bm25"
        assert hit.raw_score is None
        assert hit.raw_route == ""
    store.close()


def test_hybrid_retriever_dual_route_carries_raw_to_fusion(tmp_path) -> None:
    index, store, embedder = _seed_hybrid_index(tmp_path, with_embedder=True)
    retriever = HybridRetriever(
        bm25=Bm25Retriever(index), vector=VectorRetriever(index, embedder)
    )
    hits = retriever.retrieve(
        "营业收入十二亿五千万", top_k=5, access=_ALL_ACCESS
    )
    assert hits
    fused_with_raw = [h for h in hits if h.raw_score is not None]
    assert fused_with_raw, "双路融合后应至少有一条命中携带向量原始分"
    for hit in fused_with_raw:
        assert hit.route == "fusion"
        assert hit.raw_route == "vector"
        # 传递的不是融合分：raw_score 与融合分量纲分离。
        assert hit.score < 0.05
    # 与查询同文本的 chunk 双路命中，向量原始余弦分应为 1.0。
    top = max(hits, key=lambda h: h.raw_score if h.raw_score is not None else -2.0)
    assert abs((top.raw_score or 0.0) - 1.0) < 1e-6
    store.close()


def test_hybrid_retriever_bm25_only_fallback_has_no_raw(tmp_path) -> None:
    # 回退态：embedder 关闭（vector=None），单路直通，全部无 raw_score。
    index, store, _ = _seed_hybrid_index(tmp_path, with_embedder=False)
    retriever = HybridRetriever(bm25=Bm25Retriever(index))
    hits = retriever.retrieve("营业收入", top_k=5, access=_ALL_ACCESS)
    assert hits
    assert all(hit.raw_score is None for hit in hits)
    assert all(hit.raw_route == "" for hit in hits)
    store.close()


# ---- rerank 覆盖 ----


def test_rerank_overwrites_raw_score_and_route() -> None:
    class _Provider:
        def rerank(self, query, documents, *, top_k):
            return [0.9, 0.2]

    hits = [_vec_hit("a", 0.85), _vec_hit("b", 0.70)]
    reranked = RerankStage(_Provider()).rerank("q", hits, top_k=2)
    by_id = {hit.chunk.id: hit for hit in reranked}
    for hit in reranked:
        assert hit.route == "rerank"
        assert hit.raw_route == "rerank"
        assert hit.raw_score == hit.score
    assert by_id["a"].raw_score == 0.9
    assert by_id["b"].raw_score == 0.2


def test_rerank_disabled_passes_raw_through() -> None:
    hits = [_vec_hit("a", 0.85), _vec_hit("b", 0.70)]
    passed = RerankStage(None).rerank("q", hits, top_k=1)
    assert passed[0].raw_score == 0.85
    assert passed[0].raw_route == "vector"


# ---- RefusalPolicy 原始分口径 ----


def test_refusal_uses_raw_score_not_fusion_score() -> None:
    # 反例：融合分（~0.03）远低于阈值，但原始余弦分高于阈值 → 不拒答。
    low_fusion = _vec_hit("a", 0.90)
    low_fusion.score = 0.016  # 模拟 RRF 融合分
    assert RefusalPolicy(min_score=0.5).should_refuse("q", [low_fusion]) == (
        False,
        "",
    )


def test_refusal_low_raw_score_refuses() -> None:
    low_raw = _vec_hit("a", 0.10)
    assert RefusalPolicy(min_score=0.5).should_refuse("q", [low_raw]) == (
        True,
        REASON_LOW_SCORE,
    )


def test_refusal_threshold_zero_disables_score_gate() -> None:
    weak = _vec_hit("a", 0.01)
    assert RefusalPolicy(min_score=0.0).should_refuse("q", [weak]) == (False, "")


def test_refusal_fallback_without_raw_score_never_score_refuses() -> None:
    # 回退态：BM25-only 命中（无 raw_score）即使分数极高也不做分数拒答。
    bm25_hit = _hit("a", 99.0, "bm25")
    assert RefusalPolicy(min_score=0.5).should_refuse("q", [bm25_hit]) == (
        False,
        "",
    )
    assert RefusalPolicy(min_score=0.5).should_refuse(
        "q", [_hit("a", 0.001, "fusion")]
    ) == (False, "")


def test_refusal_mixed_hits_use_max_raw_score() -> None:
    # 一条低原始分 + 一条高原始分：取最大原始分判定 → 不拒答。
    hits = [_vec_hit("a", 0.05), _vec_hit("b", 0.80)]
    assert RefusalPolicy(min_score=0.5).should_refuse("q", hits) == (False, "")
    # 全部低于阈值 → 拒答。
    hits = [_vec_hit("a", 0.05), _vec_hit("b", 0.30)]
    assert RefusalPolicy(min_score=0.5).should_refuse("q", hits) == (
        True,
        REASON_LOW_SCORE,
    )


def test_refusal_rerank_route_participates_vector_only_not_enough() -> None:
    rerank_hit = _hit("a", 0.4, "rerank")
    rerank_hit.raw_score = 0.4
    rerank_hit.raw_route = "rerank"
    assert RefusalPolicy(min_score=0.5).should_refuse("q", [rerank_hit]) == (
        True,
        REASON_LOW_SCORE,
    )


def test_refusal_ignores_raw_score_with_unknown_route() -> None:
    # 非法 raw_route（如 bm25 伪造带 raw_score）不参与判定。
    forged = _hit("a", 5.0, "bm25")
    forged.raw_score = 5.0
    forged.raw_route = "bm25"
    assert RefusalPolicy(min_score=0.5).should_refuse("q", [forged]) == (False, "")


def test_end_to_end_fusion_then_refusal_calibration(tmp_path) -> None:
    # 端到端口径：双路检索 → 融合 → rerank 覆盖 → 阈值判定用 rerank 分。
    index, store, embedder = _seed_hybrid_index(tmp_path, with_embedder=True)

    class _Provider:
        def rerank(self, query, documents, *, top_k):
            return [0.95 for _ in documents]

    retriever = HybridRetriever(
        bm25=Bm25Retriever(index), vector=VectorRetriever(index, embedder)
    )
    hits = retriever.retrieve(
        "营业收入十二亿五千万", top_k=5, access=_ALL_ACCESS
    )
    hits = RerankStage(_Provider()).rerank("q", hits, top_k=5)
    # rerank 后所有命中 raw_route=rerank、raw=0.95 → 高阈值不拒答。
    assert RefusalPolicy(min_score=0.9).should_refuse("q", hits) == (False, "")
    assert RefusalPolicy(min_score=0.99).should_refuse("q", hits) == (
        True,
        REASON_LOW_SCORE,
    )
    store.close()
