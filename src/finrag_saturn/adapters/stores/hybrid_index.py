"""混合索引（F-03/F-04）：SQLite 持久化 + BM25 倒排 + numpy 向量，按权限前置过滤。

Indexer Protocol 的默认实现；BM25Retriever / VectorRetriever 作为双路召回适配器
供 core.retrieval.hybrid.HybridRetriever 融合（RRF）。
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Sequence

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.adapters.stores.vector_numpy import NumpyVectorIndex
from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.ingest.context import index_text
from finrag_saturn.core.ingest.validity import document_is_current
from finrag_saturn.core.protocols import EmbeddingProvider, Indexer, Retriever
from finrag_saturn.core.retrieval.bm25 import Bm25Index
from finrag_saturn.types import (
    AccessFilter,
    Chunk,
    DataLevel,
    Document,
    IndexStats,
    RetrievalHit,
)

logger = logging.getLogger(__name__)


class HybridIndex(Indexer):
    """单一索引门面：chunks/vectors 落 SQLite，内存维护 BM25 与向量结构。"""

    def __init__(
        self,
        *,
        store: SqliteStore,
        embedder: EmbeddingProvider | None = None,
        prefix_enabled: bool = True,
    ) -> None:
        self.store = store
        self.embedder = embedder
        # 运行期开关（P0-5）：BM25/embedding 共用 context.index_text；关闭时
        # 即使 anchor 带 context_version=1 也退回原文。
        self._prefix_enabled = prefix_enabled
        # 写串行化：upsert/delete/rebuild 的 store 写入与内存应用必须作为整体
        # 原子执行，防止 delete 在 upsert 中途穿插后留下幽灵切片。锁顺序固定为
        # _write_lock → _lock；读者只取 _lock，不得反向嵌套。
        self._write_lock = threading.Lock()
        # 保护 _chunks/_meta/_bm25/_vectors：搜索与 upsert/delete 并发时不得看到
        # 半更新视图。RLock 允许搜索内部（如 search → allowed_chunk_ids）重入；
        # embedding 计算与 SQLite 慢查询一律留在锁外，避免阻塞检索。
        self._lock = threading.RLock()
        self._bm25 = Bm25Index()
        self._vectors = NumpyVectorIndex()
        self._chunks: dict[str, Chunk] = {}
        self._meta: dict[str, tuple[str, DataLevel]] = {}
        self._load()

    # ---- 内存结构维护 ----

    def _load(
        self,
        rows: list[tuple[Chunk, str, str]] | None = None,
        vectors: dict[str, list[float]] | None = None,
    ) -> None:
        """用 store 快照重建内存结构；预读数据由 rebuild 在写锁内提供。"""
        rows = list(self.store.load_chunks()) if rows is None else rows
        vectors = self.store.load_vectors() if vectors is None else vectors
        # 删除流程在「删文档行 → 清索引」之间崩溃会留下孤儿切片；事实源已无
        # 文档时不得继续召回（SQLite 本地模式没有分布式回源的文档校验）。
        doc_exists: dict[str, bool] = {}
        orphaned = 0
        for chunk, corpus_id, data_level in rows:
            known = doc_exists.get(chunk.doc_id)
            if known is None:
                known = self.store.get_document(chunk.doc_id) is not None
                doc_exists[chunk.doc_id] = known
            if not known:
                orphaned += 1
                continue
            self._add_memory(chunk, corpus_id, DataLevel(data_level))
        if orphaned:
            logger.warning("索引加载：忽略 %d 个已删除文档的孤儿切片", orphaned)
        for chunk_id, vector in vectors.items():
            if chunk_id in self._chunks:
                self._vectors.add(chunk_id, vector)
                self._chunks[chunk_id].vector_ref = chunk_id

    def _add_memory(
        self, chunk: Chunk, corpus_id: str, data_level: DataLevel
    ) -> None:
        with self._lock:
            if chunk.id in self._chunks:
                self._remove_memory(chunk.id, keep_chunk=False)
            self._chunks[chunk.id] = chunk
            self._meta[chunk.id] = (corpus_id, data_level)
            self._bm25.add(
                chunk.id, index_text(chunk, prefix_enabled=self._prefix_enabled)
            )

    def _remove_memory(self, chunk_id: str, *, keep_chunk: bool = False) -> None:
        with self._lock:
            self._meta.pop(chunk_id, None)
            self._bm25.remove(chunk_id)
            self._vectors.remove([chunk_id])
            if not keep_chunk:
                self._chunks.pop(chunk_id, None)

    # ---- Indexer Protocol ----

    def upsert(self, chunks: Sequence[Chunk]) -> IndexStats:
        if not chunks:
            return self._refresh_stats("")

        doc_ids = {c.doc_id for c in chunks}

        vectors: list[list[float]] = []
        if self.embedder is not None:
            vectors = self.embedder.embed_documents(
                [
                    index_text(c, prefix_enabled=self._prefix_enabled)
                    for c in chunks
                ]
            )
            if len(vectors) != len(chunks):
                raise ProviderError(
                    f"Embedding 返回数量不符：{len(vectors)} != {len(chunks)}"
                )
            for chunk, vector in zip(chunks, vectors):
                chunk.vector_ref = chunk.id

        # 写串行化：文档存在性校验、save_chunks/save_vectors/内存应用/统计全部
        # 在同一写锁内完成，与并发 delete_document 完全串行。若校验在锁外，
        # delete 可在「校验后、写锁前」完整执行，upsert 仍写入 → 幽灵切片。
        # embedding 已在锁外计算，持锁期间不做慢操作。
        with self._write_lock:
            docs: dict[str, Document] = {}
            for doc_id in doc_ids:
                doc = self.store.get_document(doc_id)
                if doc is None:
                    raise ProviderError(f"切片所属文档未登记：{doc_id}")
                docs[doc_id] = doc

            for doc in docs.values():
                doc_chunks = [c for c in chunks if c.doc_id == doc.id]
                self.store.save_chunks(
                    doc_chunks, corpus_id=doc.corpus_id, data_level=doc.data_level.value
                )

            if vectors:
                self.store.save_vectors({c.id: v for c, v in zip(chunks, vectors)})

            with self._lock:
                for idx, chunk in enumerate(chunks):
                    doc = docs[chunk.doc_id]
                    self._add_memory(chunk, doc.corpus_id, doc.data_level)
                    if vectors:
                        self._vectors.add(chunk.id, vectors[idx])
                        chunk.vector_ref = chunk.id

            corpus_ids = {doc.corpus_id for doc in docs.values()}
            corpus_id = corpus_ids.pop() if len(corpus_ids) == 1 else ""
            stats = self._refresh_stats(corpus_id)
            self.store.save_index_stats(stats)
            return stats

    def delete_document(
        self, document_id: str, *, corpus_id: str | None = None
    ) -> None:
        """删除文档切片：与 upsert/rebuild 互斥，保证不留下内存幽灵切片。

        ``corpus_id`` 供行已被删除的清理路径传入：最终保存失败时 IngestService
        已删行、仍知道 corpus_id，须把该语料统计刷新归零，避免残留过期计数。
        行存在时以行上的 corpus_id 为准。
        """
        with self._write_lock:
            doc = self.store.get_document(document_id)
            removed = self.store.delete_chunks(document_id)
            with self._lock:
                for chunk_id in removed:
                    self._remove_memory(chunk_id)
            target = corpus_id or (doc.corpus_id if doc is not None else "")
            stats = self._refresh_stats(target)
            self.store.save_index_stats(stats)

    def rebuild(self, corpus_id: str) -> IndexStats:
        """全量重建内存索引（数据源为 SQLite 中的 chunks/vectors）。

        写锁内先读 store 快照（SQLite 读不进入 _lock，避免阻塞检索），再持
        _lock 重置内存结构并用快照重建；与并发 upsert/delete 互斥。
        """
        with self._write_lock:
            rows = list(self.store.load_chunks())
            vectors = self.store.load_vectors()
            with self._lock:
                self._bm25 = Bm25Index()
                self._vectors = NumpyVectorIndex()
                self._chunks = {}
                self._meta = {}
                self._load(rows=rows, vectors=vectors)
            stats = self._refresh_stats(corpus_id if corpus_id not in {"", "*"} else "")
            self.store.save_index_stats(stats)
            return stats

    def _refresh_stats(self, corpus_id: str) -> IndexStats:
        # doc_count 用索引口径（有切片的文档数，e2e IDX-04）：接入失败登记行
        # 不属于索引内容，避免 stats 与 rebuild 在失败接入后互相漂移。
        return IndexStats(
            corpus_id=corpus_id or "*",
            doc_count=self.store.count_indexed_documents(corpus_id or None),
            chunk_count=self.store.count_chunks(corpus_id or None),
            phase="indexed",
            updated_at=None,
        )

    # ---- 检索辅助（供 Retriever 适配器使用）----

    def allowed_chunk_ids(self, access: AccessFilter) -> set[str]:
        """权限前置过滤：先算可见 chunk 集合，再进入打分（F-10）。"""
        with self._lock:
            if access.is_empty:
                return set()
            # R-06：按文档有效期过滤；缓存每个文档一次，避免逐切片查库。
            docs: dict[str, bool] = {}
            allowed: set[str] = set()
            for chunk_id, (corpus_id, level) in self._meta.items():
                if not access.allows(corpus_id, level):
                    continue
                chunk = self._chunks.get(chunk_id)
                if chunk is None:
                    continue
                valid = docs.get(chunk.doc_id)
                if valid is None:
                    doc = self.store.get_document(chunk.doc_id)
                    valid = doc is not None and document_is_current(doc)
                    docs[chunk.doc_id] = valid
                if valid:
                    allowed.add(chunk_id)
            return allowed

    def get_chunk(self, chunk_id: str) -> Chunk | None:
        with self._lock:
            return self._chunks.get(chunk_id)

    def search_bm25(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        with self._lock:
            allowed = self.allowed_chunk_ids(access)
            if not allowed:
                return []
            # BM25 原始分无界（不与余弦/rerank 分同量纲），不参与拒答阈值：
            # raw_score 保持 None、raw_route 为空（T0-2）。
            return [
                RetrievalHit(chunk=self._chunks[chunk_id], score=score, route="bm25")
                for chunk_id, score in self._bm25.search(
                    query, top_k=top_k, allowed=allowed
                )
                if chunk_id in self._chunks
            ]

    def search_vector(
        self, query_vector: Sequence[float], *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        with self._lock:
            allowed = self.allowed_chunk_ids(access)
            if not allowed or len(self._vectors) == 0:
                return []
            # NumpyVectorIndex 双方 L2 归一化，score 即余弦相似度（有界 [-1, 1]）：
            # 原始分写入 raw_score/raw_route="vector"，供拒答阈值判定（T0-2）。
            return [
                RetrievalHit(
                    chunk=self._chunks[chunk_id],
                    score=score,
                    route="vector",
                    raw_score=score,
                    raw_route="vector",
                )
                for chunk_id, score in self._vectors.search(
                    query_vector, top_k=top_k, allowed=allowed
                )
                if chunk_id in self._chunks
            ]


class Bm25Retriever(Retriever):
    """BM25 一路召回（TQ-4 可用 ES 实现替换同一 Retriever 契约）。"""

    def __init__(self, index: HybridIndex) -> None:
        self.index = index

    def retrieve(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        return self.index.search_bm25(query, top_k=top_k, access=access)


class VectorRetriever(Retriever):
    """向量一路召回；Embedding 关闭时不参与融合。"""

    def __init__(self, index: HybridIndex, embedder: EmbeddingProvider) -> None:
        self.index = index
        self.embedder = embedder

    def retrieve(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        query_vector = self.embedder.embed_query(query)
        return self.index.search_vector(query_vector, top_k=top_k, access=access)
