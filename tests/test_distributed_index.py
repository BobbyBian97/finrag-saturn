"""DistributedIndex 单元测试（T2b）：fake store/引擎替身，无任何基础设施。

覆盖：
- upsert → replace_document_chunks 调用契约（按 doc 分组、corpus/level 参数、
  文档登记校验、embedding 锁外先行、旧引擎点清理）；
- RetrievalHit 回源组装：doc_version 补偿窗口丢弃 / PG 缺失丢弃 / 顺序与
  分数保持 / oversample 截断；
- 权限过滤语义（空集合默认拒绝不触引擎、通配、级别过滤）；
- delete_document 删除传播与统计刷新；rebuild 全量重建路径；
- 引擎资源缺失（集合/index 不存在）时删除容忍为 no-op（回归）；
- 引擎适配器 fail-closed（不可达端口）；Retriever 等价物直通。
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

from finrag_saturn.adapters.stores.distributed_index import (
    _OVERSAMPLE,
    DistributedBm25Retriever,
    DistributedIndex,
    DistributedVectorRetriever,
)
from finrag_saturn.adapters.stores.index_common import IndexPoint, access_filter_spec
from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.protocols import Indexer
from finrag_saturn.types import (
    AccessFilter,
    Chunk,
    DataLevel,
    Document,
    IndexStats,
    ParseStatus,
    RetrievalHit,
)

_DIM = 3


class FakeEmbedder:
    """确定性假向量：无网络；记录 embed_documents 的输入文本。"""

    def __init__(self, dim: int = _DIM) -> None:
        self.dim = dim
        self.documents_calls: list[list[str]] = []
        self.query_calls: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.documents_calls.append(list(texts))
        return [[float(len(t) % 9), 1.0, 0.25] for t in texts]

    def embed_query(self, text: str) -> list[float]:
        self.query_calls.append(text)
        return [1.0, 1.0, 1.0]


class FakeVectorEngine:
    """QdrantIndex 的替身：记录调用并维护内存点表。"""

    def __init__(self) -> None:
        self.points: dict[str, IndexPoint] = {}
        self.upserted: list[list[IndexPoint]] = []
        self.deleted_ids: list[list[str]] = []
        self.deleted_docs: list[str] = []
        self.recreated: list[int | None] = []
        self.search_calls: list[dict] = []
        self.scripted: list[tuple[str, float]] = []

    def ensure_collection(self, dim: int) -> None:  # pragma: no cover - 真实引擎内部
        raise AssertionError("facade 不直接调 ensure_collection")

    def upsert_points(self, points: list[IndexPoint]) -> None:
        self.upserted.append(list(points))
        for p in points:
            self.points[p.chunk_id] = p

    def delete_points_by_ids(self, chunk_ids: list[str]) -> None:
        self.deleted_ids.append(list(chunk_ids))
        for cid in chunk_ids:
            self.points.pop(cid, None)

    def delete_document(self, doc_id: str) -> None:
        self.deleted_docs.append(doc_id)
        for p in list(self.points.values()):
            if p.doc_id == doc_id:
                del self.points[p.chunk_id]

    def recreate(self, dim: int | None) -> None:
        self.recreated.append(dim)
        self.points.clear()

    def search(
        self, query_vector: list[float], *, top_k: int, access: AccessFilter
    ) -> list[tuple[str, float]]:
        self.search_calls.append({"top_k": top_k, "access": access})
        return list(self.scripted[:top_k])


class FakeKeywordEngine:
    """MeiliIndex 的替身。"""

    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}
        self.upserted: list[list[IndexPoint]] = []
        self.deleted_ids: list[list[str]] = []
        self.deleted_docs: list[str] = []
        self.cleared = 0
        self.search_calls: list[dict] = []
        self.scripted: list[tuple[str, float]] = []

    def upsert_documents(self, points: list[IndexPoint]) -> None:
        self.upserted.append(list(points))
        for p in points:
            self.docs[p.chunk_id] = {
                "chunk_id": p.chunk_id,
                "index_text": p.index_text,
                "doc_id": p.doc_id,
            }

    def delete_documents(self, chunk_ids: list[str]) -> None:
        self.deleted_ids.append(list(chunk_ids))
        for cid in chunk_ids:
            self.docs.pop(cid, None)

    def delete_document(self, doc_id: str) -> None:
        self.deleted_docs.append(doc_id)
        for cid, doc in list(self.docs.items()):
            if doc["doc_id"] == doc_id:
                del self.docs[cid]

    def clear(self) -> None:
        self.cleared += 1
        self.docs.clear()

    def search(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[tuple[str, float]]:
        self.search_calls.append({"top_k": top_k, "access": access})
        return list(self.scripted[:top_k])


class FakeStore:
    """PgStore 的结构替身：实现 DistributedChunkSource 所需方法。"""

    def __init__(self) -> None:
        self.documents: dict[str, Document] = {}
        self.rows: dict[str, tuple[Chunk, str, str, int]] = {}
        self.replace_calls: list[dict] = []
        self.deleted_doc_calls: list[str] = []
        self.stats_saved: list[IndexStats] = []
        self.advisory_lock_seen: list[bool] = []
        self.lock_events: list[str] = []

    @contextmanager
    def index_rebuild_lock(self):
        """模拟 PgStore 的重建会话级 advisory lock。"""
        self.lock_events.append("enter")
        try:
            yield
        finally:
            self.lock_events.append("exit")

    def get_document(self, document_id: str) -> Document | None:
        return self.documents.get(document_id)

    def replace_document_chunks(
        self,
        document_id: str,
        chunks: list[Chunk],
        *,
        corpus_id: str,
        data_level: str,
        doc_version: int | None = None,
        advisory_lock: bool = True,
    ) -> list[str]:
        self.replace_calls.append(
            {
                "doc_id": document_id,
                "chunk_ids": [c.id for c in chunks],
                "corpus_id": corpus_id,
                "data_level": data_level,
                "doc_version": doc_version,
            }
        )
        self.advisory_lock_seen.append(advisory_lock)
        removed = [
            cid for cid, (c, _, _, _) in self.rows.items() if c.doc_id == document_id
        ]
        for cid in removed:
            del self.rows[cid]
        version = doc_version
        if version is None:
            doc = self.documents.get(document_id)
            version = doc.version if doc is not None else 1
        for c in chunks:
            self.rows[c.id] = (c, corpus_id, data_level, version)
        return removed

    def get_chunks_by_ids(self, ids: list[str]) -> list[tuple[Chunk, str, str, int]]:
        return [self.rows[i] for i in ids if i in self.rows]

    def load_chunks(self) -> list[tuple[Chunk, str, str]]:
        return [(c, corpus, level) for c, corpus, level, _ in self.rows.values()]

    def delete_chunks(self, document_id: str) -> list[str]:
        self.deleted_doc_calls.append(document_id)
        removed = [
            cid for cid, (c, _, _, _) in self.rows.items() if c.doc_id == document_id
        ]
        for cid in removed:
            del self.rows[cid]
        return removed

    def count_documents(self, corpus_id: str | None = None) -> int:
        if corpus_id:
            return sum(1 for d in self.documents.values() if d.corpus_id == corpus_id)
        return len(self.documents)

    def count_indexed_documents(self, corpus_id: str | None = None) -> int:
        # 索引口径（e2e IDX-04）：只统计已产生切片的文档。
        doc_ids = {c.doc_id for c, _, _, _ in self.rows.values()}
        if corpus_id:
            return sum(
                1 for d in self.documents.values()
                if d.corpus_id == corpus_id and d.id in doc_ids
            )
        return sum(1 for d in self.documents.values() if d.id in doc_ids)

    def count_chunks(self, corpus_id: str | None = None) -> int:
        if corpus_id:
            return sum(1 for _, c, _, _ in self.rows.values() if c == corpus_id)
        return len(self.rows)

    def save_index_stats(self, stats: IndexStats) -> None:
        self.stats_saved.append(stats)


def _doc(doc_id: str = "d1", *, corpus: str = "research",
         level: DataLevel = DataLevel.INTERNAL, version: int = 1) -> Document:
    return Document(
        id=doc_id,
        corpus_id=corpus,
        title=f"文档 {doc_id}",
        source_uri=f"s/{doc_id}.pdf",
        format="pdf",
        data_level=level,
        parse_status=ParseStatus.INDEXED,
        version=version,
    )


def _chunk(chunk_id: str, doc_id: str = "d1", *, seq: int = 0,
           text: str = "营业收入增长", anchor: dict | None = None) -> Chunk:
    return Chunk(id=chunk_id, doc_id=doc_id, seq=seq, text=text, anchor=anchor or {})


def _access(corpuses: set[str], levels: set[DataLevel]) -> AccessFilter:
    return AccessFilter(
        allowed_corpuses=frozenset(corpuses), allowed_levels=frozenset(levels)
    )


def _build(store=None, embedder=None, qdrant=None, meili=None) -> DistributedIndex:
    store = store or FakeStore()
    return DistributedIndex(
        store=store,
        embedder=embedder or FakeEmbedder(),
        qdrant=qdrant or FakeVectorEngine(),
        meili=meili or FakeKeywordEngine(),
    )


# ---- 装配与 fail-closed ----


def test_rebuild_uses_cross_process_advisory_lock() -> None:
    """全量重建必须持有 store 的跨进程锁，防止与 worker 接入互相覆盖。"""
    store = FakeStore()
    store.documents["d1"] = _doc("d1")
    idx = _build(store=store)
    idx.upsert([_chunk("c1", "d1")])
    assert store.lock_events == []  # 普通写入走 PG 事务级锁，不占会话锁
    idx.rebuild("*")
    assert store.lock_events == ["enter", "exit"]


def test_distributed_index_satisfies_indexer_protocol() -> None:
    assert isinstance(_build(), Indexer)


def test_missing_embedder_fails_closed() -> None:
    with pytest.raises(ProviderError, match="embedding"):
        DistributedIndex(
            store=FakeStore(),
            embedder=None,
            qdrant=FakeVectorEngine(),
            meili=FakeKeywordEngine(),
        )


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:1", "http://127.0.0.1:9"]
)
def test_qdrant_unreachable_fails_closed(url: str) -> None:
    """连接拒绝/无服务端口必须 fail-closed（依赖已装时才跑，无基础设施）。"""
    pytest.importorskip("qdrant_client")
    from finrag_saturn.adapters.stores.qdrant_index import QdrantIndex

    with pytest.raises(ProviderError, match="fail-closed"):
        QdrantIndex(url=url, timeout=2, admin_timeout=2)


def test_meili_unreachable_fails_closed() -> None:
    pytest.importorskip("meilisearch")
    from finrag_saturn.adapters.stores.meili_index import MeiliIndex

    with pytest.raises(ProviderError, match="fail-closed"):
        MeiliIndex(url="http://127.0.0.1:1", api_key="", index_uid="x", timeout=2)


def test_qdrant_delete_tolerates_missing_collection(monkeypatch) -> None:
    """集合不存在（404）：按 id / 按文档删点为 no-op 不抛（真实适配器层）。

    对应真实触发：全新部署首次 upsert 前删除，或 rebuild 空库按设计删集合
    后删除——Qdrant 对缺失集合返回 404（UnexpectedResponse.status_code），
    删除缺失资源是 no-op；与 search 的 404 容忍同风格。
    """
    pytest.importorskip("qdrant_client")
    from finrag_saturn.adapters.stores import qdrant_index as qdmod

    class NotFound404(Exception):
        status_code = 404

    class MockClient:
        def __init__(self, **kwargs) -> None:
            pass

        def get_collections(self):  # 构造期连通校验
            return object()

        def delete(self, **kwargs):
            raise NotFound404("Collection not found")

    monkeypatch.setattr("qdrant_client.QdrantClient", MockClient)
    idx = qdmod.QdrantIndex(url="http://mocked", collection="finrag_x")
    assert idx.delete_points_by_ids([uuid.uuid4().hex]) is None  # 集合缺失 = no-op
    assert idx.delete_document("d-fresh") is None  # 无此文档的任何引擎残留


def test_qdrant_delete_other_errors_still_fail_closed(monkeypatch) -> None:
    """非 404 的删除失败（网络/鉴权/服务端错误）仍 fail-closed 抛 ProviderError。"""
    pytest.importorskip("qdrant_client")
    from finrag_saturn.adapters.stores import qdrant_index as qdmod

    class NetworkBoom(Exception):
        status_code = 503

    class MockClient:
        def __init__(self, **kwargs) -> None:
            pass

        def get_collections(self):
            return object()

        def delete(self, **kwargs):
            raise NetworkBoom("gateway unavailable")

    monkeypatch.setattr("qdrant_client.QdrantClient", MockClient)
    idx = qdmod.QdrantIndex(url="http://mocked", collection="finrag_x")
    with pytest.raises(ProviderError, match="按 id 删点"):
        idx.delete_points_by_ids([uuid.uuid4().hex])
    with pytest.raises(ProviderError, match="按文档删点"):
        idx.delete_document("d-fresh")


def test_meili_delete_documents_tolerates_missing_index(monkeypatch) -> None:
    """index 不存在（index_not_found）：按 id 批删为 no-op 不抛（真实适配器层）。

    ``delete_document``（按 filter）本就容忍 index_not_found，按 id 批删对齐；
    对应全新部署 / 引擎全新未初始化时的删除路径。
    """
    pytest.importorskip("meilisearch")
    from finrag_saturn.adapters.stores import meili_index as mmod

    class IndexNotFound(Exception):
        def __init__(self) -> None:
            self.code = "index_not_found"
            super().__init__("Index `finrag_x` not found")

    class MockIndex:
        def delete_documents(self, ids=None, filter=None):
            raise IndexNotFound()

    class MockClient:
        def __init__(self, url, api_key=None, timeout=None) -> None:
            pass

        def version(self):  # 构造期连通+鉴权校验
            return "mocked"

        def get_index(self, uid):
            return MockIndex()

    monkeypatch.setattr("meilisearch.Client", MockClient)
    idx = mmod.MeiliIndex(
        url="http://mocked", api_key="", index_uid="finrag_x", timeout=2
    )
    assert idx.delete_documents(["c1"]) is None  # index 缺失 = no-op（本修复）
    assert idx.delete_document("d-fresh") is None  # 既有容忍顺带锁定


def test_meili_delete_documents_other_errors_still_fail_closed(monkeypatch) -> None:
    """非 index_not_found 的删除失败仍 fail-closed 抛 ProviderError。"""
    pytest.importorskip("meilisearch")
    from finrag_saturn.adapters.stores import meili_index as mmod

    class AuthBoom(Exception):
        code = "invalid_api_key"

    class MockIndex:
        def delete_documents(self, ids=None, filter=None):
            raise AuthBoom("bad key")

    class MockClient:
        def __init__(self, url, api_key=None, timeout=None) -> None:
            pass

        def version(self):
            return "mocked"

        def get_index(self, uid):
            return MockIndex()

    monkeypatch.setattr("meilisearch.Client", MockClient)
    idx = mmod.MeiliIndex(
        url="http://mocked", api_key="", index_uid="finrag_x", timeout=2
    )
    with pytest.raises(ProviderError, match="按 id 删除失败"):
        idx.delete_documents(["c1"])


# ---- upsert 调用契约 ----


def test_upsert_groups_by_doc_with_pg_contract() -> None:
    store = FakeStore()
    store.documents["d1"] = _doc("d1")
    store.documents["d2"] = _doc("d2", corpus="news", level=DataLevel.PUBLIC)
    embedder = FakeEmbedder()
    idx = _build(store=store, embedder=embedder)
    chunks = [
        _chunk("c1", "d1", seq=0, text="甲"),
        _chunk("c2", "d2", seq=0, text="乙乙"),
        _chunk("c3", "d1", seq=1, text="丙丙丙"),
    ]

    stats = idx.upsert(chunks)

    # embedding 先于 PG 写（锁外）：embed_documents 拿到 index_text 文本。
    assert embedder.documents_calls[0] == ["甲", "乙乙", "丙丙丙"]
    # 逐 doc 调 replace_document_chunks，corpus/level 取自文档行。
    assert sorted(call["doc_id"] for call in store.replace_calls) == ["d1", "d2"]
    calls = {call["doc_id"]: call for call in store.replace_calls}
    assert calls["d1"]["chunk_ids"] == ["c1", "c3"]
    assert calls["d1"]["corpus_id"] == "research"
    assert calls["d1"]["data_level"] == "internal"
    assert calls["d1"]["doc_version"] is None  # 缺省：PG 事务内读当前版本
    assert calls["d2"]["corpus_id"] == "news" and calls["d2"]["data_level"] == "public"
    assert store.advisory_lock_seen == [True, True]
    # 引擎收到与 PG 同步的点：向量按 chunk 全局配对（非按 doc zip）。
    # 注：doc 分组遍历序不保证，按 id 校验配对正确性。
    vec_points = [p for batch in idx.qdrant.upserted for p in batch]
    assert sorted(p.chunk_id for p in vec_points) == ["c1", "c2", "c3"]
    by_id = {p.chunk_id: p for p in vec_points}
    assert by_id["c2"].vector == [float(len("乙乙") % 9), 1.0, 0.25]
    assert by_id["c2"].corpus_id == "news"
    assert by_id["c1"].doc_version == 1  # payload 副本 = 文档当前 version
    assert all(p.vector for p in vec_points)
    # vector_ref 标记与本地语义一致。
    assert all(c.vector_ref == c.id for c in chunks)
    # PG 行带 doc_version 快照。
    assert store.rows["c2"][3] == 1
    # 多语料 → stats corpus_id 空串聚合为 "*"。
    assert stats.corpus_id == "*"
    assert store.stats_saved and store.stats_saved[-1] is stats


def test_upsert_requires_registered_document() -> None:
    store = FakeStore()
    store.documents["d1"] = _doc("d1")
    idx = _build(store=store)
    with pytest.raises(ProviderError, match="切片所属文档未登记：d9"):
        idx.upsert([_chunk("c1", "d1"), _chunk("c9", "d9")])
    # 校验失败时不得写 PG、不得写引擎。
    assert store.replace_calls == []
    assert idx.qdrant.upserted == [] and idx.meili.upserted == []


def test_upsert_embedding_count_mismatch_never_writes() -> None:
    store = FakeStore()
    store.documents["d1"] = _doc("d1")

    class BadEmbedder(FakeEmbedder):
        def embed_documents(self, texts):
            return [[0.0] * _DIM] * (len(texts) - 1)

    idx = _build(store=store, embedder=BadEmbedder())
    with pytest.raises(ProviderError, match="Embedding 返回数量不符"):
        idx.upsert([_chunk("c1", "d1"), _chunk("c2", "d1")])
    assert store.replace_calls == [] and idx.qdrant.upserted == []


def test_upsert_purges_stale_engine_points_except_reused_ids() -> None:
    store = FakeStore()
    store.documents["d1"] = _doc("d1")
    idx = _build(store=store)
    idx.upsert([_chunk("old1", "d1", text="旧一"), _chunk("keep", "d1", text="保留")])
    idx.qdrant.deleted_ids.clear()
    idx.meili.deleted_ids.clear()

    # 重放：keep id 复用 + 新增一片；old1 换新 id。
    idx.upsert([_chunk("keep", "d1", text="保留"), _chunk("new1", "d1", text="新一")])

    # 同 id 复用不清引擎；旧 id old1 清干净。
    assert idx.qdrant.deleted_ids == [["old1"]]
    assert idx.meili.deleted_ids == [["old1"]]
    assert "old1" not in idx.qdrant.points and "old1" not in idx.meili.docs
    assert "keep" in idx.qdrant.points and "new1" in idx.qdrant.points


def test_upsert_empty_batch_refreshes_stats_only() -> None:
    store = FakeStore()
    idx = _build(store=store)
    stats = idx.upsert([])
    assert stats.corpus_id == "*" and stats.chunk_count == 0
    assert store.replace_calls == [] and idx.qdrant.upserted == []


# ---- 回源组装：补偿窗口 / 引擎残留 / 顺序分数 ----


def _seed_search_fixture(store: FakeStore, idx: DistributedIndex) -> None:
    store.documents["d1"] = _doc("d1")
    store.documents["d2"] = _doc("d2", version=5)
    idx.upsert([_chunk("f1", "d1", text="一"), _chunk("f2", "d1", text="二")])
    # d2 的切片快照 version=4，而文档当前 version=5 → 补偿窗口内。
    store.replace_calls.clear()
    store.rows["s1"] = (_chunk("s1", "d2", text="旧版本"), "research", "internal", 4)


def test_assembly_keeps_order_and_scores() -> None:
    store = FakeStore()
    idx = _build(store=store)
    _seed_search_fixture(store, idx)
    idx.qdrant.scripted = [("f1", 0.9), ("f2", 0.5)]
    access = _access({"research"}, {DataLevel.INTERNAL})
    hits = idx.search_vector([1.0, 1.0, 1.0], top_k=5, access=access)
    assert [h.chunk.id for h in hits] == ["f1", "f2"]
    assert [h.score for h in hits] == [0.9, 0.5]
    assert all(h.route == "vector" and h.raw_route == "vector" for h in hits)
    assert hits[0].raw_score == 0.9  # 余弦原始分参与拒答阈值


def test_assembly_drops_stale_doc_version_and_engine_drift() -> None:
    store = FakeStore()
    idx = _build(store=store)
    _seed_search_fixture(store, idx)
    # 引擎返回：合法 f1、PG 缺失 ghost、补偿窗口 s1、合法 f2。
    idx.qdrant.scripted = [("f1", 0.9), ("ghost", 0.8), ("s1", 0.7), ("f2", 0.6)]
    access = _access({"research"}, {DataLevel.INTERNAL})
    hits = idx.search_vector([1.0, 1.0, 1.0], top_k=5, access=access)
    assert [h.chunk.id for h in hits] == ["f1", "f2"]
    # 文档行整体消失（含缓存）时同批全部丢弃。
    del store.documents["d1"]
    del store.documents["d2"]
    hits = idx.search_vector([1.0, 1.0, 1.0], top_k=5, access=access)
    assert hits == []


def test_assembly_doc_version_cache_counts_once_per_search() -> None:
    store = FakeStore()
    idx = _build(store=store)
    store.documents["d1"] = _doc("d1", version=2)
    store.rows["a1"] = (_chunk("a1", "d1"), "research", "internal", 2)
    store.rows["a2"] = (_chunk("a2", "d1"), "research", "internal", 2)
    store.rows["a3"] = (_chunk("a3", "d1"), "research", "internal", 2)
    calls: list[str] = []
    real_get = store.get_document

    def counting_get(document_id):
        calls.append(document_id)
        return real_get(document_id)

    store.get_document = counting_get  # type: ignore[method-assign]
    idx.qdrant.scripted = [("a1", 0.9), ("a2", 0.8), ("a3", 0.7)]
    access = _access({"research"}, {DataLevel.INTERNAL})
    hits = idx.search_vector([1.0, 1.0, 1.0], top_k=5, access=access)
    assert len(hits) == 3
    assert calls.count("d1") == 1


def test_bm25_route_has_no_raw_score() -> None:
    store = FakeStore()
    idx = _build(store=store)
    _seed_search_fixture(store, idx)
    idx.meili.scripted = [("f1", 0.99), ("f2", 0.5)]
    access = _access({"research"}, {DataLevel.INTERNAL})
    hits = idx.search_bm25("营收", top_k=5, access=access)
    assert [h.chunk.id for h in hits] == ["f1", "f2"]
    assert all(h.route == "bm25" for h in hits)
    assert all(h.raw_score is None and h.raw_route == "" for h in hits)


def test_oversample_trims_to_top_k() -> None:
    store = FakeStore()
    idx = _build(store=store)
    store.documents["d1"] = _doc("d1")
    store.rows = {
        f"o{i}": (_chunk(f"o{i}", "d1"), "research", "internal", 1) for i in range(9)
    }
    idx.qdrant.scripted = [(f"o{i}", 1.0 - i / 10) for i in range(9)]
    access = _access({"research"}, {DataLevel.INTERNAL})
    # 引擎被请求 top_k*OVERSAMPLE，返回后截断到 top_k（保持引擎排名序）。
    hits = idx.search_vector([1.0, 1.0, 1.0], top_k=3, access=access)
    assert idx.qdrant.search_calls[-1]["top_k"] == 3 * _OVERSAMPLE
    assert [h.chunk.id for h in hits] == ["o0", "o1", "o2"]
    # BM25 同一 oversample 语义。
    idx.meili.scripted = [(f"o{i}", 0.9) for i in range(9)]
    hits = idx.search_bm25("营收", top_k=2, access=access)
    assert idx.meili.search_calls[-1]["top_k"] == 2 * _OVERSAMPLE
    assert [h.chunk.id for h in hits] == ["o0", "o1"]


# ---- 权限过滤语义（构造层）----


def test_assemble_drops_expired_document_hits() -> None:
    """R-06：分布式回源组装时丢弃已过期/未生效文档的引擎命中。"""
    store = FakeStore()
    doc = _doc("d1")
    doc.expiry_date = "2000-01-01"
    store.documents["d1"] = doc
    store.rows["c1"] = (
        _chunk("c1", "d1"),
        "research",
        "internal",
        1,
    )
    meili = FakeKeywordEngine()
    meili.scripted = [("c1", 0.9)]
    idx = _build(store=store, meili=meili)
    access = _access({"research"}, {DataLevel.INTERNAL})
    assert idx.search_bm25("q", top_k=5, access=access) == []

    doc.expiry_date = None
    assert idx.search_bm25("q", top_k=5, access=access)


def test_meili_filter_for_spec_nests_or_correctly() -> None:
    """Meili 顶层数组是 AND、内层数组是 OR：多 grant 必须放进同一内层。"""
    from finrag_saturn.adapters.stores.index_common import AccessSpec
    from finrag_saturn.adapters.stores.meili_index import meili_filter_for_spec

    spec = AccessSpec((("a", "internal"), ("b", "sensitive")))
    assert meili_filter_for_spec(spec) == [
        [
            'corpus_id IN ["a"] AND data_level IN ["internal"]',
            'corpus_id IN ["b"] AND data_level IN ["sensitive"]',
        ]
    ]
    wildcard = AccessSpec(((None, "public"), (None, "internal")))
    assert meili_filter_for_spec(wildcard) == [
        ['data_level IN ["public"]', 'data_level IN ["internal"]']
    ]


def test_meili_search_uses_short_timeout(monkeypatch) -> None:
    """检索客户端与任务等待客户端使用独立超时，避免热路径被 1200s 拖死。"""
    pytest.importorskip("meilisearch")
    captured: list[int] = []

    class MockClient:
        def __init__(self, url, api_key=None, timeout=None) -> None:
            self.timeout = timeout
            captured.append(timeout)

        def version(self):
            return "mocked"

    monkeypatch.setattr("meilisearch.Client", MockClient)
    from finrag_saturn.adapters.stores.meili_index import MeiliIndex

    idx = MeiliIndex(
        url="http://mocked",
        api_key="",
        index_uid="finrag_x",
        timeout=1200,
        search_timeout=7,
    )
    assert captured == [1200, 7]
    assert idx._search_timeout == 7


def test_assemble_refills_when_expired_hits_dominate() -> None:
    """有效期后置过滤耗尽前 3 倍取样时，应扩大取样而不是直接拒答。"""
    store = FakeStore()
    meili = FakeKeywordEngine()
    scripted: list[tuple[str, float]] = []
    for index in range(6):
        doc_id = f"expired-{index}"
        doc = _doc(doc_id)
        doc.expiry_date = "2000-01-01"
        store.documents[doc_id] = doc
        chunk_id = f"c{index}"
        store.rows[chunk_id] = (
            _chunk(chunk_id, doc_id),
            "research",
            "internal",
            1,
        )
        scripted.append((chunk_id, 1.0 - index * 0.01))
    valid = _doc("valid")
    store.documents["valid"] = valid
    store.rows["c-valid"] = (
        _chunk("c-valid", "valid"),
        "research",
        "internal",
        1,
    )
    scripted.append(("c-valid", 0.5))
    meili.scripted = scripted
    idx = _build(store=store, meili=meili)
    hits = idx.search_bm25(
        "q", top_k=2, access=_access({"research"}, {DataLevel.INTERNAL})
    )
    assert [hit.chunk.id for hit in hits] == ["c-valid"]


def test_access_filter_spec_semantics() -> None:
    assert access_filter_spec(_access(set(), {DataLevel.PUBLIC})) is None
    assert access_filter_spec(_access({"a"}, set())) is None
    # 通配语料 → corpus=None。
    spec = access_filter_spec(_access({"*"}, {DataLevel.PUBLIC, DataLevel.INTERNAL}))
    assert spec is not None and spec.pairs == (
        (None, "internal"),
        (None, "public"),
    )
    spec = access_filter_spec(_access({"b", "a"}, {DataLevel.SENSITIVE}))
    assert spec is not None and spec.pairs == (
        ("a", "sensitive"),
        ("b", "sensitive"),
    )
    # 成对授权：不得展开为笛卡尔积。
    pair_spec = access_filter_spec(
        AccessFilter(
            allowed_pairs=frozenset(
                {
                    ("a", DataLevel.INTERNAL),
                    ("b", DataLevel.SENSITIVE),
                }
            )
        )
    )
    assert pair_spec is not None and pair_spec.pairs == (
        ("a", "internal"),
        ("b", "sensitive"),
    )


def test_meili_filter_strings() -> None:
    from finrag_saturn.adapters.stores.meili_index import meili_filter_strings

    assert meili_filter_strings([], ["internal"]) == ['data_level IN ["internal"]']
    assert meili_filter_strings(["a", "b"], ["public"]) == [
        'corpus_id IN ["a", "b"]',
        'data_level IN ["public"]',
    ]


def test_empty_access_sets_never_touch_engines() -> None:
    idx = _build()
    empty_corpus = _access(set(), {DataLevel.INTERNAL})
    empty_levels = _access({"research"}, set())
    for access in (empty_corpus, empty_levels):
        assert idx.search_bm25("营收", top_k=5, access=access) == []
        assert idx.search_vector([1.0, 1.0, 1.0], top_k=5, access=access) == []
    assert idx.qdrant.search_calls == [] and idx.meili.search_calls == []


# ---- delete / rebuild ----


def test_delete_document_propagates_and_refreshes_stats() -> None:
    store = FakeStore()
    store.documents["d1"] = _doc("d1")
    idx = _build(store=store)
    idx.upsert([_chunk("c1", "d1", text="一"), _chunk("c2", "d1", text="二")])

    idx.delete_document("d1")

    assert store.deleted_doc_calls == ["d1"]
    assert sorted(idx.qdrant.deleted_ids[-1]) == ["c1", "c2"]
    assert sorted(idx.meili.deleted_ids[-1]) == ["c1", "c2"]
    # doc_id 兜底删除（drift 清理）始终执行。
    assert idx.qdrant.deleted_docs == ["d1"] and idx.meili.deleted_docs == ["d1"]
    assert store.rows == {}
    stats = store.stats_saved[-1]
    assert stats.corpus_id == "research" and stats.chunk_count == 0


def test_delete_document_with_explicit_corpus_when_row_gone() -> None:
    store = FakeStore()
    store.documents["d1"] = _doc("d1")
    idx = _build(store=store)
    idx.upsert([_chunk("c1", "d1", text="一")])
    store.documents.clear()  # 行已被删的清理路径

    idx.delete_document("d1", corpus_id="research")

    stats = store.stats_saved[-1]
    assert stats.corpus_id == "research"


def test_delete_document_on_fresh_deployment_is_noop() -> None:
    """全新部署删除从未索引的文档：不抛错、doc_id 兜底仍执行、统计刷新。

    真实触发路径（回归锚点）：分布式模式全新部署后删除未索引文档（重解析
    前删除/错误回滚/删除已失败文档）——引擎端无任何资源（集合/index 尚未
    创建），「引擎里不存在」就是 no-op，PG 是唯一事实源，不得冒泡为 API 500。
    """
    store = FakeStore()
    store.documents["d-fresh"] = _doc("d-fresh")
    idx = _build(store=store)

    idx.delete_document("d-fresh")

    # removed 为空 → 按 id 删除不触发；doc_id 兜底删除（drift 清理）恒执行。
    assert idx.qdrant.deleted_ids == [] and idx.meili.deleted_ids == []
    assert idx.qdrant.deleted_docs == ["d-fresh"]
    assert idx.meili.deleted_docs == ["d-fresh"]
    assert store.rows == {}
    stats = store.stats_saved[-1]
    assert stats.corpus_id == "research" and stats.chunk_count == 0


def test_delete_document_when_engine_never_written() -> None:
    """PG 有切片行但引擎从未写入（反向 drift，如元数据 ETL 后未 rebuild）。

    removed 非空 → 双引擎按 id 删除被调且对不存在的资源 no-op，删除仍正常
    落地并刷新统计。
    """
    store = FakeStore()
    store.documents["d-etl"] = _doc("d-etl")
    store.rows["c1"] = (_chunk("c1", "d-etl"), "research", "internal", 1)
    store.rows["c2"] = (_chunk("c2", "d-etl"), "research", "internal", 1)
    idx = _build(store=store)  # 引擎点表为空：全部删除对象都不存在

    idx.delete_document("d-etl")

    assert sorted(idx.qdrant.deleted_ids[-1]) == ["c1", "c2"]
    assert sorted(idx.meili.deleted_ids[-1]) == ["c1", "c2"]
    assert idx.qdrant.deleted_docs == ["d-etl"] and idx.meili.deleted_docs == ["d-etl"]
    stats = store.stats_saved[-1]
    assert stats.corpus_id == "research" and stats.chunk_count == 0


def test_rebuild_reembeds_and_recreates_engines() -> None:
    store = FakeStore()
    store.documents["d1"] = _doc("d1", version=3)
    idx = _build(store=store)
    idx.upsert([_chunk("c1", "d1", text="一"), _chunk("c2", "d1", text="二")])
    # 制造引擎 drift：PG 无、引擎有的残留点。
    idx.qdrant.points["ghost"] = IndexPoint(
        chunk_id="ghost", doc_id="d1", corpus_id="research", data_level="internal",
        doc_version=3, seq=9, index_text="x", vector=[0.0, 0.0, 0.0],
    )
    idx.meili.docs["ghost"] = {"chunk_id": "ghost", "doc_id": "d1"}
    embedder = FakeEmbedder()
    idx.embedder = embedder

    stats = idx.rebuild("research")

    # 全量重嵌入 + 集合按实际维度重建 + 残留清干净。
    assert embedder.documents_calls and len(embedder.documents_calls[0]) == 2
    assert idx.qdrant.recreated == [_DIM]
    assert idx.meili.cleared == 1
    assert set(idx.qdrant.points) == {"c1", "c2"}
    assert set(idx.meili.docs) == {"c1", "c2"}
    assert [p.doc_version for p in idx.qdrant.points.values()] == [3, 3]
    assert stats.corpus_id == "research" and stats.chunk_count == 2
    assert store.stats_saved[-1] is stats


def test_rebuild_skips_chunks_of_deleted_documents() -> None:
    store = FakeStore()
    store.documents["d1"] = _doc("d1")
    idx = _build(store=store)
    idx.upsert([_chunk("c1", "d1", text="一")])
    store.documents.clear()  # 文档已删但切片行残留（中断态）
    idx.qdrant.points.clear()

    stats = idx.rebuild("")

    assert idx.qdrant.points == {}
    assert stats.corpus_id == "*"


def test_rebuild_empty_corpus_clears_engines_without_recreate_dim() -> None:
    store = FakeStore()
    idx = _build(store=store)
    stats = idx.rebuild("research")
    assert idx.qdrant.recreated == [None]  # 只删不建
    assert idx.meili.cleared == 1
    assert stats.chunk_count == 0 and stats.corpus_id == "research"


# ---- Retriever 等价物 ----


def test_distributed_retrievers_pass_through() -> None:
    store = FakeStore()
    idx = _build(store=store)
    _seed_search_fixture(store, idx)
    idx.meili.scripted = [("f1", 0.9)]
    idx.qdrant.scripted = [("f2", 0.8)]
    access = _access({"research"}, {DataLevel.INTERNAL})

    bm25 = DistributedBm25Retriever(idx)
    hits = bm25.retrieve("营收", top_k=5, access=access)
    assert isinstance(hits[0], RetrievalHit) and hits[0].route == "bm25"

    embedder = FakeEmbedder()
    vector = DistributedVectorRetriever(idx, embedder)
    hits = vector.retrieve("营收", top_k=5, access=access)
    assert embedder.query_calls == ["营收"]
    assert hits[0].route == "vector" and hits[0].chunk.id == "f2"


def test_qdrant_point_id_uuid_direct_and_uuid5_derived() -> None:
    from finrag_saturn.adapters.stores.qdrant_index import _point_id

    # 历史纯 hex 形态仍直解（行为与旧版一致）
    hex_id = uuid.uuid4().hex
    assert _point_id(hex_id) == str(uuid.UUID(hex_id))
    # 真实 chunk id 为 {doc_id}-{seq:04d}，非 UUID：uuid5 确定性派生合法点 id
    derived = _point_id("d1-a-0")
    assert str(uuid.UUID(derived)) == derived
    assert _point_id("d1-a-0") == derived  # 同输入同输出（删除依赖该映射）
    # 空 id：fail-closed
    with pytest.raises(ProviderError, match="chunk id"):
        _point_id("")
