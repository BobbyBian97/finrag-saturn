"""分布式索引门面（T2b，方案 §6）：PG 唯一事实源 + Qdrant/Meili 检索引擎。

分工与一致性模型：

- **PG 是 chunks 的唯一事实源**：``upsert`` 逐文档调用
  ``PgStore.replace_document_chunks``（单事务 delete+insert + 语料级
  advisory lock + doc_version 快照），引擎只是可随时从 PG 全量重建的缓存。
- **Qdrant** 承担向量一路（Cosine），**Meilisearch** 承担 BM25 一路；两引擎
  只产出 ``chunk_id + 分数``，RetrievalHit 由 ``get_chunks_by_ids`` 回 PG 组装。
- **doc_version 补偿窗口过滤**：回源后比对切片写入时的版本快照与文档当前
  ``documents.version``（一次检索内按 doc_id 缓存）；不一致（离线重接入
  version+1 尚未完成替换）即丢弃——旧版本切片绝不进入答案。PG 已不存在的
  引擎残留 id 同样丢弃：引擎允许 drift，答案必须来自 PG 事实源。
- 写路径（upsert/delete/rebuild）持写锁串行，语义对齐 HybridIndex 的
  「写串行化防幽灵切片」；embedding 在锁外计算（rebuild 全量重嵌入除外，
  见 rebuild docstring）。

oversample 说明：引擎请求 ``top_k * _OVERSAMPLE`` 再过滤后截断到 ``top_k``。
理由：补偿窗口内引擎仍会把旧版本切片排在高分段，若引擎只请求同 top_k，
过滤后有效命中数会塌缩且窗口外合法切片无法补位；过采样让窗口内仍能凑满
top_k 个合法命中——与本地「allowed 集合前置过滤后取 top_k」的语义对齐。
被丢弃的旧版本切片不会被任何分数补位（不虚假抬分），截断仅取引擎排名序。

``replace_document_chunks`` 的 ``doc_version`` 参数不显式传值：PG 事务内
读取 documents.version 的当前值才是权威快照（upsert 前预读的版本可能已被
并发重接入 bump）；payload/doc 里的 doc_version 只是尽力而为的展示副本。
"""
from __future__ import annotations

import threading
from collections.abc import Sequence
from contextlib import nullcontext
from typing import Protocol

from finrag_saturn.adapters.stores.index_common import IndexPoint, access_filter_spec
from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.ingest.context import index_text
from finrag_saturn.core.ingest.validity import document_is_current
from finrag_saturn.core.protocols import EmbeddingProvider
from finrag_saturn.types import (
    AccessFilter,
    Chunk,
    Document,
    IndexStats,
    RetrievalHit,
)

# 引擎过采样倍数（检索热路径）：见模块 docstring 的 oversample 说明。
_OVERSAMPLE = 3

# 「文档当前版本」缓存哨兵：区分「未查询」与「文档已删（None）」。
_UNSET = object()


class DistributedChunkSource(Protocol):
    """PG 事实源的结构子集（PgStore 满足；测试用 fake 可另行实现）。

    ``replace_document_chunks`` / ``get_chunks_by_ids`` 为 T2b 扩展面，
    不纳入 core.protocols 的共享角色协议（SQLite 默认路径无写时版本语义）。
    """

    def get_document(self, document_id: str) -> Document | None: ...

    def load_chunks(self) -> list[tuple[Chunk, str, str]]: ...

    def delete_chunks(self, document_id: str) -> list[str]: ...

    def replace_document_chunks(
        self,
        document_id: str,
        chunks: Sequence[Chunk],
        *,
        corpus_id: str,
        data_level: str,
        doc_version: int | None = None,
        advisory_lock: bool = True,
    ) -> list[str]: ...

    def get_chunks_by_ids(self, ids: Sequence[str]) -> list[tuple[Chunk, str, str, int]]: ...

    def count_documents(self, corpus_id: str | None = None) -> int: ...

    def count_indexed_documents(self, corpus_id: str | None = None) -> int: ...

    def count_chunks(self, corpus_id: str | None = None) -> int: ...

    def save_index_stats(self, stats: IndexStats) -> None: ...


class VectorEngine(Protocol):
    """向量引擎门面（QdrantIndex 实现；测试可用 fake 替身）。"""

    def ensure_collection(self, dim: int) -> None: ...

    def upsert_points(self, points: Sequence[IndexPoint]) -> None: ...

    def delete_points_by_ids(self, chunk_ids: Sequence[str]) -> None: ...

    def delete_document(self, doc_id: str) -> None: ...

    def recreate(self, dim: int | None) -> None: ...

    def search(
        self, query_vector: Sequence[float], *, top_k: int, access: AccessFilter
    ) -> list[tuple[str, float]]: ...


class KeywordEngine(Protocol):
    """BM25 引擎门面（MeiliIndex 实现；测试可用 fake 替身）。"""

    def upsert_documents(self, points: Sequence[IndexPoint]) -> None: ...

    def delete_documents(self, chunk_ids: Sequence[str]) -> None: ...

    def delete_document(self, doc_id: str) -> None: ...

    def clear(self) -> None: ...

    def search(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[tuple[str, float]]: ...


class DistributedIndex:
    """Indexer 协议的分布式实现：PG 事实源 + Qdrant/Meili 引擎组合门面。"""

    def __init__(
        self,
        *,
        store: DistributedChunkSource,
        embedder: EmbeddingProvider | None,
        qdrant: VectorEngine,
        meili: KeywordEngine,
        prefix_enabled: bool = True,
    ) -> None:
        if embedder is None:
            # 分布式后端向量由 Qdrant 承担，embedding 是硬依赖而非可选项。
            raise ProviderError(
                "FINRAG_INDEX_BACKEND=distributed 需要 embedding Provider"
                "（FINRAG_EMBEDDING_ENABLE=true），不提供无向量降级路径"
            )
        self.store = store
        self.embedder = embedder
        self.qdrant = qdrant
        self.meili = meili
        self._prefix_enabled = prefix_enabled
        # 写串行化：PG 替换 + 双引擎写入 + 统计落库作为整体执行，与并发
        # delete_document/rebuild 互斥，防止引擎半写或统计漂移。
        self._write_lock = threading.Lock()

    def _rebuild_guard(self):
        """跨进程重建锁：PgStore 提供会话级 advisory lock，其余 store 退化为
        进程内 ``_write_lock``（测试 fake / 本地模式）。"""
        lock = getattr(self.store, "index_rebuild_lock", None)
        return lock() if lock is not None else nullcontext()

    # ---- Indexer Protocol ----

    def upsert(self, chunks: Sequence[Chunk]) -> IndexStats:
        if not chunks:
            stats = self._refresh_stats("")
            self.store.save_index_stats(stats)
            return stats

        # embedding 锁外计算（慢操作不阻塞并发删除/检索）。
        texts = [index_text(c, prefix_enabled=self._prefix_enabled) for c in chunks]
        vectors = self.embedder.embed_documents(texts)
        if len(vectors) != len(chunks):
            raise ProviderError(
                f"Embedding 返回数量不符：{len(vectors)} != {len(chunks)}"
            )
        text_by_id = {c.id: t for c, t in zip(chunks, texts)}
        vector_by_id = {c.id: v for c, v in zip(chunks, vectors)}
        for chunk in chunks:
            chunk.vector_ref = chunk.id

        with self._write_lock:
            # 文档存在性校验（文案对齐 HybridIndex）：未登记文档直接拒绝。
            docs: dict[str, Document] = {}
            for doc_id in {c.doc_id for c in chunks}:
                doc = self.store.get_document(doc_id)
                if doc is None:
                    raise ProviderError(f"切片所属文档未登记：{doc_id}")
                docs[doc_id] = doc

            # PG 先行（唯一事实源）：逐文档单事务替换；引擎随后同步。
            # doc_version 不显式传：PG 事务内读当前版本即权威快照。
            points: list[IndexPoint] = []
            stale_ids: list[str] = []
            for doc in docs.values():
                doc_chunks = [c for c in chunks if c.doc_id == doc.id]
                new_ids = {c.id for c in doc_chunks}
                removed = self.store.replace_document_chunks(
                    doc.id,
                    doc_chunks,
                    corpus_id=doc.corpus_id,
                    data_level=doc.data_level.value,
                )
                # 同 id 复用（重试重放）不是 stale，不得从引擎删除新点。
                stale_ids.extend(r for r in removed if r not in new_ids)
                points.extend(
                    self._point(doc, c, text_by_id[c.id], vector_by_id[c.id])
                    for c in doc_chunks
                )

            if stale_ids:
                self.qdrant.delete_points_by_ids(stale_ids)
                self.meili.delete_documents(stale_ids)
            self.qdrant.upsert_points(points)
            self.meili.upsert_documents(points)

            corpus_ids = {doc.corpus_id for doc in docs.values()}
            corpus_id = corpus_ids.pop() if len(corpus_ids) == 1 else ""
            stats = self._refresh_stats(corpus_id)
            self.store.save_index_stats(stats)
            return stats

    def delete_document(
        self, document_id: str, *, corpus_id: str | None = None
    ) -> None:
        """删除文档切片：PG 先删（事实源）拿被删 id，引擎随后清干净。

        ``corpus_id`` 供行已被删除的清理路径传入（对齐 HybridIndex 语义）：
        IngestService 最终保存失败时行已删、仍知道语料，统计刷新归零需要
        目标语料；行存在时以行上的 corpus_id 为准。除按 id 删除外，还按
        doc_id 过滤兜底清除引擎残留（引擎允许 drift，但有删就删干净）。
        """
        with self._write_lock:
            doc = self.store.get_document(document_id)
            removed = self.store.delete_chunks(document_id)
            if removed:
                self.qdrant.delete_points_by_ids(removed)
                self.meili.delete_documents(removed)
            self.qdrant.delete_document(document_id)
            self.meili.delete_document(document_id)
            target = corpus_id or (doc.corpus_id if doc is not None else "")
            stats = self._refresh_stats(target)
            self.store.save_index_stats(stats)

    def rebuild(self, corpus_id: str) -> IndexStats:
        """从 PG 全量重建两引擎（一致性门：引擎可随时从事实源恢复）。

        全量重嵌入在写锁内执行：rebuild 是排他管理操作（对齐本地 rebuild 持
        锁语义），期间 upsert/delete 串行等待，避免交错导致引擎缺写。Qdrant
        选择「删除集合重建」以同步重置向量维度与 payload 索引（换 embedding
        模型的唯一通道）；Meili 保持 index 结构、清空文档重写。

        ``corpus_id`` 语义对齐 HybridIndex.rebuild：重建范围恒为全库 chunks
        （引擎为全局结构），corpus_id 仅决定统计刷新的目标语料。
        """
        with self._write_lock, self._rebuild_guard():
            rows = list(self.store.load_chunks())
            points: list[IndexPoint] = []
            if rows:
                texts = [
                    index_text(chunk, prefix_enabled=self._prefix_enabled)
                    for chunk, _, _ in rows
                ]
                vectors = self.embedder.embed_documents(texts)
                if len(vectors) != len(rows):
                    raise ProviderError(
                        f"Embedding 返回数量不符：{len(vectors)} != {len(rows)}"
                    )
                versions: dict[str, int] = {}
                for (chunk, row_corpus, row_level), vector, text in zip(
                    rows, vectors, texts
                ):
                    doc_version = versions.get(chunk.doc_id)
                    if doc_version is None:
                        doc = self.store.get_document(chunk.doc_id)
                        if doc is None:
                            # 文档已删但残留切片行：唯一事实源已裁决，跳过写入。
                            continue
                        doc_version = doc.version
                        versions[chunk.doc_id] = doc_version
                    points.append(
                        self._point(
                            None,
                            chunk,
                            text,
                            vector,
                            doc_version=doc_version,
                            corpus_id=row_corpus,
                            data_level=row_level,
                        )
                    )
            dim = len(points[0].vector) if points else None
            self.qdrant.recreate(dim)
            self.meili.clear()
            if points:
                self.qdrant.upsert_points(points)
                self.meili.upsert_documents(points)
            stats = self._refresh_stats(corpus_id if corpus_id not in {"", "*"} else "")
            self.store.save_index_stats(stats)
            return stats

    # ---- 检索（供 Retriever 适配器使用）----

    def search_bm25(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        if access_filter_spec(access) is None:
            return []
        # 有效期是 PG 侧后置过滤：若前若干名全是过期/未生效文档，需要向
        # 引擎扩大取样重试，否则合法文档排在第 16 名时会被误判为无依据。
        requested = max(top_k, 1) * _OVERSAMPLE
        hits: list[RetrievalHit] = []
        for _ in range(4):
            engine_hits = self.meili.search(
                query, top_k=requested, access=access
            )
            # BM25 原始分无界，不参与拒答阈值：raw_score=None（T0-2）。
            hits = self._assemble(engine_hits, route="bm25")
            if len(hits) >= top_k or len(engine_hits) < requested:
                break
            requested *= 3
        return hits[:top_k]

    def search_vector(
        self, query_vector: Sequence[float], *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        if access_filter_spec(access) is None:
            return []
        requested = max(top_k, 1) * _OVERSAMPLE
        hits: list[RetrievalHit] = []
        for _ in range(4):
            engine_hits = self.qdrant.search(
                query_vector, top_k=requested, access=access
            )
            # score 即余弦相似度（有界 [-1, 1]）：原始分写入 raw_score/raw_route，
            # 供拒答阈值判定（T0-2）。
            hits = self._assemble(
                engine_hits, route="vector", raw_route="vector"
            )
            if len(hits) >= top_k or len(engine_hits) < requested:
                break
            requested *= 3
        return hits[:top_k]

    def _assemble(
        self,
        engine_hits: Sequence[tuple[str, float]],
        *,
        route: str,
        raw_route: str = "",
    ) -> list[RetrievalHit]:
        """引擎命中 → PG 回源组装 RetrievalHit（T2b 核心）。

        引擎只给 (chunk_id, 分数)；按 id 回 PG 取 (Chunk, corpus, level,
        doc_version)，随后做两级过滤：PG 无此切片（引擎残留）丢弃；
        doc_version 快照 ≠ 文档当前 version（补偿窗口）丢弃。命中顺序与
        分数保持引擎排名（不重排、不补位）。
        """
        if not engine_hits:
            return []
        rows = self.store.get_chunks_by_ids([chunk_id for chunk_id, _ in engine_hits])
        by_id = {row[0].id: row for row in rows}
        current_versions: dict[str, int | None] = {}
        valid_docs: dict[str, bool] = {}
        hits: list[RetrievalHit] = []
        for chunk_id, score in engine_hits:
            row = by_id.get(chunk_id)
            if row is None:
                continue  # 引擎残留：PG 事实源已无此切片。
            chunk, _corpus_id, _level, doc_version = row
            current = current_versions.get(chunk.doc_id, _UNSET)
            if current is _UNSET:
                doc = self.store.get_document(chunk.doc_id)
                current = doc.version if doc is not None else None
                valid_docs[chunk.doc_id] = (
                    doc is not None and document_is_current(doc)
                )
                current_versions[chunk.doc_id] = current
            if current is None or int(current) != int(doc_version):
                continue  # 补偿窗口：文档版本已 bump，旧切片不得进入答案。
            if not valid_docs.get(chunk.doc_id, False):
                continue  # R-06：未生效/已过期法规不参与召回。
            hit = RetrievalHit(
                chunk=chunk,
                score=score,
                route=route,
                raw_score=score if raw_route else None,
                raw_route=raw_route,
            )
            hits.append(hit)
        return hits

    # ---- 内部工具 ----

    def _point(
        self,
        doc: Document | None,
        chunk: Chunk,
        text: str,
        vector: Sequence[float],
        *,
        doc_version: int | None = None,
        corpus_id: str | None = None,
        data_level: str | None = None,
    ) -> IndexPoint:
        """Chunk → IndexPoint；upsert 走 Document 行，rebuild 走显式参数。"""
        anchor = chunk.anchor or {}
        section_path = anchor.get("section_path")
        if not isinstance(section_path, (list, tuple)):
            section_path = []
        clause = anchor.get("clause")
        return IndexPoint(
            chunk_id=chunk.id,
            doc_id=chunk.doc_id,
            corpus_id=corpus_id or (doc.corpus_id if doc is not None else ""),
            data_level=data_level or (doc.data_level.value if doc is not None else ""),
            # payload 副本尽力而为；权威快照在 PG chunks 行上。
            doc_version=int(
                doc_version if doc_version is not None
                else (doc.version if doc is not None else 1)
            ),
            seq=int(chunk.seq),
            is_table=bool(chunk.is_table),
            section_path=[str(item) for item in section_path],
            clause=str(clause) if clause else None,
            index_text=text,
            vector=[float(x) for x in vector],
        )

    def _refresh_stats(self, corpus_id: str) -> IndexStats:
        # 与 HybridIndex 相同的索引口径（e2e IDX-04）：仅统计有切片的文档。
        return IndexStats(
            corpus_id=corpus_id or "*",
            doc_count=self.store.count_indexed_documents(corpus_id or None),
            chunk_count=self.store.count_chunks(corpus_id or None),
            phase="indexed",
            updated_at=None,
        )


class DistributedBm25Retriever:
    """BM25 一路召回（分布式）：Meili 检索 + PG 回源，Retriever 契约等价物。"""

    def __init__(self, index: DistributedIndex) -> None:
        self.index = index

    def retrieve(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        return self.index.search_bm25(query, top_k=top_k, access=access)


class DistributedVectorRetriever:
    """向量一路召回（分布式）：Qdrant 余弦检索 + PG 回源。"""

    def __init__(self, index: DistributedIndex, embedder: EmbeddingProvider) -> None:
        self.index = index
        self.embedder = embedder

    def retrieve(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        query_vector = self.embedder.embed_query(query)
        return self.index.search_vector(query_vector, top_k=top_k, access=access)
