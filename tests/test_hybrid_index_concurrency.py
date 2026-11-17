"""HybridIndex 并发读写：搜索线程不得因并发 upsert/delete 出现 KeyError。

单个写线程循环 upsert/delete_document，多个读线程循环 BM25/向量检索、权限过滤
与切片读取；收集线程异常并断言为空。不依赖真实 Embedding 服务。
"""
from __future__ import annotations

import threading
import time

from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.types import (
    AccessFilter,
    Chunk,
    DataLevel,
    Document,
    ParseStatus,
)


class FakeEmbedder:
    """确定性假向量：按文本长度生成固定维向量，无网络与随机性。"""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[float(len(text) % 7), 1.0, float(len(text) % 3)] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.5, 0.25]


def test_concurrent_search_during_upsert_and_delete(tmp_path) -> None:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    try:
        index = HybridIndex(store=store, embedder=FakeEmbedder())
        store.save_document(
            Document(
                id="concurrent-doc",
                corpus_id="research",
                title="并发文档",
                source_uri=str(tmp_path / "并发.txt"),
                format="txt",
                data_level=DataLevel.INTERNAL,
                parse_status=ParseStatus.INDEXED,
            )
        )
        access = AccessFilter(
            allowed_corpuses=frozenset({"research"}),
            allowed_levels=frozenset({DataLevel.INTERNAL}),
        )
        stop = threading.Event()
        errors: list[BaseException] = []

        def _writer() -> None:
            try:
                round_no = 0
                while not stop.is_set():
                    round_no += 1
                    chunks = [
                        Chunk(
                            id=f"c{round_no}-{seq}",
                            doc_id="concurrent-doc",
                            seq=seq,
                            text=f"营业收入同比增长 {round_no} {seq}",
                        )
                        for seq in range(5)
                    ]
                    index.upsert(chunks)
                    index.delete_document("concurrent-doc")
            except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        def _reader() -> None:
            try:
                while not stop.is_set():
                    index.search_bm25("营业收入", top_k=5, access=access)
                    index.search_vector([1.0, 0.5, 0.25], top_k=5, access=access)
                    index.allowed_chunk_ids(access)
                    index.get_chunk("c1-0")
            except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        threads = [threading.Thread(target=_writer)]
        threads += [threading.Thread(target=_reader) for _ in range(3)]
        for thread in threads:
            thread.start()
        time.sleep(0.8)
        stop.set()
        for thread in threads:
            thread.join(5.0)

        assert not any(thread.is_alive() for thread in threads), "并发线程未退出"
        assert errors == [], f"并发检索出现异常：{errors!r}"
    finally:
        store.close()


class GatedSaveChunksStore(SqliteStore):
    """save_chunks 写入后阻塞在 gate 上，用于复现 PROBE E 写并发穿插。"""

    def __init__(self, db_path: str) -> None:
        super().__init__(db_path)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.gate_next = False

    def save_chunks(self, chunks, *, corpus_id: str, data_level: str) -> None:
        super().save_chunks(chunks, corpus_id=corpus_id, data_level=data_level)
        if self.gate_next:
            self.gate_next = False
            self.entered.set()
            if not self.release.wait(5.0):
                raise RuntimeError("测试 gate 超时")


def test_probe_e_delete_serialized_with_upsert_no_ghost_chunks(tmp_path) -> None:
    """upsert 在 save_chunks 后暂停时 delete 必须等写锁，恢复后不得残留幽灵切片。"""
    store = GatedSaveChunksStore(str(tmp_path / "finrag.db"))
    try:
        index = HybridIndex(store=store)
        store.save_document(
            Document(
                id="ghost-doc",
                corpus_id="research",
                title="并发文档",
                source_uri=str(tmp_path / "并发.txt"),
                format="txt",
                data_level=DataLevel.INTERNAL,
                parse_status=ParseStatus.INDEXED,
            )
        )
        chunks = [
            Chunk(
                id=f"ghost-{seq}",
                doc_id="ghost-doc",
                seq=seq,
                text=f"营业收入同比增长 {seq}",
            )
            for seq in range(30)
        ]
        access = AccessFilter(
            allowed_corpuses=frozenset({"research"}),
            allowed_levels=frozenset({DataLevel.INTERNAL}),
        )
        errors: list[BaseException] = []

        def _upsert() -> None:
            try:
                index.upsert(chunks)
            except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        def _delete() -> None:
            try:
                index.delete_document("ghost-doc")
            except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        store.gate_next = True
        upsert_thread = threading.Thread(target=_upsert)
        upsert_thread.start()
        assert store.entered.wait(2.0), "upsert 未进入 save_chunks"

        delete_thread = threading.Thread(target=_delete)
        delete_thread.start()
        # upsert 仍持写锁：delete 必须被阻塞（存活），不能穿插执行。
        delete_thread.join(0.2)
        assert delete_thread.is_alive(), "delete 未被写锁串行化"

        store.release.set()
        upsert_thread.join(5.0)
        delete_thread.join(5.0)
        assert not upsert_thread.is_alive() and not delete_thread.is_alive()
        assert errors == []
        assert store.count_chunks() == 0
        assert index.get_chunk("ghost-0") is None
        assert index.allowed_chunk_ids(access) == set()
        assert index.search_bm25("营业收入", top_k=10, access=access) == []
    finally:
        store.release.set()
        store.close()


class GatedGetDocumentStore(SqliteStore):
    """首次 get_document 读到 doc 后阻塞：模拟「已读到旧 doc、尚未进入写锁」窗口。"""

    def __init__(self, db_path: str) -> None:
        super().__init__(db_path)
        self.gate_doc_id: str | None = None
        self.read = threading.Event()
        self.release = threading.Event()
        self._gated = False

    def get_document(self, document_id: str) -> Document | None:
        doc = super().get_document(document_id)
        if (
            not self._gated
            and self.gate_doc_id is not None
            and document_id == self.gate_doc_id
        ):
            self._gated = True
            self.read.set()
            if not self.release.wait(5.0):
                raise RuntimeError("测试 gate 超时")
        return doc


def test_p2_document_check_inside_write_lock_serializes_with_delete(tmp_path) -> None:
    """P2 回归：存在性校验在写锁内，删除不得在「已读 doc、未写锁」窗口完成。"""
    store = GatedGetDocumentStore(str(tmp_path / "finrag.db"))
    try:
        index = HybridIndex(store=store)
        store.save_document(
            Document(
                id="p2-doc",
                corpus_id="research",
                title="存在性校验文档",
                source_uri=str(tmp_path / "p2.txt"),
                format="txt",
                data_level=DataLevel.INTERNAL,
                parse_status=ParseStatus.INDEXED,
            )
        )
        chunks = [
            Chunk(
                id=f"p2-{seq}",
                doc_id="p2-doc",
                seq=seq,
                text=f"营业收入同比增长 {seq}",
            )
            for seq in range(3)
        ]
        access = AccessFilter(
            allowed_corpuses=frozenset({"research"}),
            allowed_levels=frozenset({DataLevel.INTERNAL}),
        )
        errors: list[BaseException] = []

        def _upsert() -> None:
            try:
                index.upsert(chunks)
            except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        def _delete() -> None:
            try:
                # 本测试只验证索引写锁串行化；生产删除顺序为
                # 「先条件删文档行，再按 corpus_id 清理索引」。
                index.delete_document("p2-doc")
                store.delete_document("p2-doc")
            except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        store.gate_doc_id = "p2-doc"
        upsert_thread = threading.Thread(target=_upsert)
        upsert_thread.start()
        assert store.read.wait(2.0), "upsert 未读到文档"

        delete_thread = threading.Thread(target=_delete)
        delete_thread.start()
        # 新实现校验在写锁内：delete 必须被串行化，gate 释放前不能完成。
        # 旧实现校验在锁外：此刻 delete 可完整执行并结束（本断言即失败）。
        delete_thread.join(0.2)
        assert delete_thread.is_alive(), "delete 未被写锁串行化"

        store.release.set()
        upsert_thread.join(5.0)
        delete_thread.join(5.0)
        assert not upsert_thread.is_alive() and not delete_thread.is_alive()
        assert errors == []
        # 删除最终完成：DB、内存与 BM25 均不得残留幽灵切片。
        assert store.count_chunks() == 0
        assert all(index.get_chunk(f"p2-{seq}") is None for seq in range(3))
        assert index.allowed_chunk_ids(access) == set()
        assert index.search_bm25("营业收入", top_k=10, access=access) == []
    finally:
        store.release.set()
        store.close()
