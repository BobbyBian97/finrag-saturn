"""接入一致性回归：条件写防复活、删除终态、failed 清理与删除/重提竞态。

对应 Agent3 复现的 PROBE A/B/C/D 与终验 P2/P3 场景。全部使用假 Loader 与
Event 同步，不触发真实 PDF 解析，不使用长 sleep。
"""
from __future__ import annotations

import threading
import uuid
from pathlib import Path

import pytest

from finrag_saturn.adapters.parsers.ofd import OfdLoader
from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.exceptions import ConflictError, IngestError, ProviderError
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.services.corpus_service import CorpusService
from finrag_saturn.services.ingest_service import IngestService
from finrag_saturn.types import (
    AccessFilter,
    ChunkPolicy,
    DataLevel,
    Document,
    IndexStats,
    ParseStatus,
)

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
)

ACCESS = AccessFilter(
    allowed_corpuses=frozenset({"research"}),
    allowed_levels=frozenset({DataLevel.INTERNAL}),
)


def _fake_document(source: str | Path, meta: dict | None) -> Document:
    path = Path(source)
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        text = _TEXT
    merged: dict = {"filename": path.name, "text": "", "blocks": []}
    if meta:
        merged.update(meta)
    doc = Document(
        id=uuid.uuid4().hex,
        corpus_id="",
        title=path.stem,
        source_uri=str(path),
        format=path.suffix.lstrip(".").lower() or "txt",
        meta=merged,
    )
    doc.meta["text"] = text
    doc.meta["blocks"] = (
        [{"text": text, "page": None, "section": None, "is_table": False}]
        if text.strip()
        else []
    )
    return doc


class FakeLoader:
    formats = frozenset({"txt"})

    def __init__(self) -> None:
        self.calls = 0

    def load(self, source, *, meta: dict | None = None) -> Document:
        self.calls += 1
        return _fake_document(source, meta)


class BlockingToggleLoader(FakeLoader):
    """解析时阻塞在 gate；fail=True 时放行后抛错（复现 PROBE A/B）。"""

    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.gate = threading.Event()
        self.fail = False

    def load(self, source, *, meta: dict | None = None) -> Document:
        self.calls += 1
        self.started.set()
        if not self.gate.wait(5.0):
            raise RuntimeError("测试 gate 超时")
        if self.fail:
            raise RuntimeError("模拟解析失败")
        return _fake_document(source, meta)


def _registry(loader) -> LoaderRegistry:
    registry = LoaderRegistry()
    registry.register(loader)
    registry.register(OfdLoader())
    return registry


def _service(
    store: SqliteStore, loader, indexer: HybridIndex | None = None
) -> IngestService:
    return IngestService(
        loaders=_registry(loader),
        chunker=FixedWindowChunker(
            ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
        ),
        indexer=indexer if indexer is not None else HybridIndex(store=store),
        store=store,
        audit_logger=store,
    )


def _run_process(service: IngestService, document_id: str) -> tuple[threading.Thread, list]:
    errors: list[BaseException] = []

    def _run() -> None:
        try:
            service.process(document_id)
        except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
            errors.append(exc)

    thread = threading.Thread(target=_run)
    thread.start()
    return thread, errors


# ---------------------------------------------------------------------------
# 条件写单元
# ---------------------------------------------------------------------------
def test_update_document_if_exists_never_inserts(tmp_path) -> None:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    try:
        missing = Document(
            id="missing-doc",
            corpus_id="research",
            title="不存在",
            source_uri=str(tmp_path / "missing.txt"),
            format="txt",
            parse_status=ParseStatus.INDEXED,
        )
        assert store.update_document_if_exists(missing) is False
        assert store.get_document("missing-doc") is None
        assert store.count_documents() == 0

        store.save_document(missing)
        original_created = store.get_document("missing-doc").created_at
        missing.title = "更新后的标题"
        missing.parse_status = ParseStatus.FAILED
        missing.version = 2
        missing.meta = {"error": "x"}

        assert store.update_document_if_exists(missing) is True
        saved = store.get_document("missing-doc")
        assert saved is not None
        assert saved.title == "更新后的标题"
        assert saved.parse_status is ParseStatus.FAILED
        assert saved.version == 2
        assert saved.meta == {"error": "x"}
        assert saved.created_at == original_created  # 不更新 created_at
        assert store.count_documents() == 1
    finally:
        store.close()


# ---------------------------------------------------------------------------
# PROBE A：重提解析期间旁路删除 → 解析失败不得复活
# ---------------------------------------------------------------------------
def test_probe_a_resubmit_failure_does_not_resurrect_deleted_row(tmp_path) -> None:
    loader = BlockingToggleLoader()
    loader.gate.set()  # 首次接入不阻塞
    store = SqliteStore(str(tmp_path / "finrag.db"))
    service = _service(store, loader)
    try:
        path = tmp_path / "重提.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.ingest(str(path), corpus_id="research")
        assert store.get_document(doc_id).parse_status is ParseStatus.INDEXED
        assert store.count_chunks("research") > 0

        loader.started.clear()
        loader.gate.clear()
        loader.fail = True
        service.prepare(str(path), corpus_id="research")

        thread, errors = _run_process(service, doc_id)
        try:
            assert loader.started.wait(2.0), "重提解析未开始"
            # 绕过 API 守卫：索引与文档行都直接删除。
            service.indexer.delete_document(doc_id)
            store.delete_document(doc_id)
        finally:
            loader.gate.set()
        thread.join(5.0)
        assert not thread.is_alive()
        assert errors and isinstance(errors[0], IngestError)
        # 失败写回为条件写：行不得复活，切片保持删除状态。
        assert store.get_document(doc_id) is None
        assert store.count_chunks("research") == 0
    finally:
        loader.gate.set()
        store.close()


# ---------------------------------------------------------------------------
# PROBE B：首次接入解析期间删除 → 失败不得复活
# ---------------------------------------------------------------------------
def test_probe_b_first_ingest_failure_does_not_resurrect_deleted_row(tmp_path) -> None:
    loader = BlockingToggleLoader()
    loader.fail = True
    store = SqliteStore(str(tmp_path / "finrag.db"))
    service = _service(store, loader)
    try:
        path = tmp_path / "首次.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.prepare(str(path), corpus_id="research")
        assert store.get_document(doc_id).parse_status is ParseStatus.PENDING

        thread, errors = _run_process(service, doc_id)
        try:
            assert loader.started.wait(2.0), "首次解析未开始"
            store.delete_document(doc_id)
        finally:
            loader.gate.set()
        thread.join(5.0)
        assert not thread.is_alive()
        assert errors and isinstance(errors[0], IngestError)
        assert "模拟解析失败" in str(errors[0])
        assert store.get_document(doc_id) is None
        assert store.count_documents() == 0
        assert store.count_chunks("research") == 0
    finally:
        loader.gate.set()
        store.close()


# ---------------------------------------------------------------------------
# PROBE C：upsert 之后、最终 INDEXED 保存之前删除 → 清理切片且不复活
# ---------------------------------------------------------------------------
class DeleteOnStatsStore(SqliteStore):
    """首次 save_index_stats 时删除目标行（模拟 upsert 后、最终保存前被删）。"""

    def __init__(self, db_path: str) -> None:
        super().__init__(db_path)
        self.victim: str | None = None
        self.triggered = threading.Event()

    def save_index_stats(self, stats: IndexStats) -> None:
        if self.victim is not None and not self.triggered.is_set():
            self.triggered.set()
            self._execute("DELETE FROM documents WHERE id = ?", (self.victim,))
        super().save_index_stats(stats)


def test_probe_c_delete_after_upsert_before_final_save_cleans_index(tmp_path) -> None:
    loader = FakeLoader()
    store = DeleteOnStatsStore(str(tmp_path / "finrag.db"))
    service = _service(store, loader)
    try:
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        # 首次接入：upsert 之前没有 delete_document 的统计保存，可精确命中
        # 「upsert 内 save_index_stats（切片已写）→ 最终 INDEXED 保存之前」。
        doc_id = service.prepare(str(path), corpus_id="research")
        store.victim = doc_id
        with pytest.raises(IngestError, match="已被删除"):
            service.process(doc_id)

        assert store.triggered.is_set()
        assert store.get_document(doc_id) is None
        # 最终条件写失败后必须清理刚写入的切片：DB 与内存都不得残留。
        assert store.count_chunks("research") == 0
        assert service.indexer.allowed_chunk_ids(ACCESS) == set()
        assert service.indexer.search_bm25("营业收入", top_k=10, access=ACCESS) == []
        # 清理路径还须刷新语料统计：行已删时由 corpus_id 参数兜底，不得残留
        # 上一轮 upsert 写入的 chunk_count。
        stats = store.index_stats("research")
        assert stats is not None and stats.chunk_count == 0
    finally:
        store.close()


# ---------------------------------------------------------------------------
# PROBE D 类：prepare/process 与删除的行级竞态
# ---------------------------------------------------------------------------
class DeleteAfterFindStore(SqliteStore):
    """find_document_by_source 取到 existing 后立即删除行（模拟读取后删除）。"""

    def __init__(self, db_path: str) -> None:
        super().__init__(db_path)
        self.delete_after_find = False

    def find_document_by_source(self, corpus_id: str, source_uri: str):
        doc = super().find_document_by_source(corpus_id, source_uri)
        if doc is not None and self.delete_after_find:
            self.delete_after_find = False
            self._execute("DELETE FROM documents WHERE id = ?", (doc.id,))
        return doc


def test_prepare_raises_conflict_when_row_deleted_after_existing_fetch(tmp_path) -> None:
    loader = FakeLoader()
    store = DeleteAfterFindStore(str(tmp_path / "finrag.db"))
    service = _service(store, loader)
    try:
        path = tmp_path / "重提冲突.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.ingest(str(path), corpus_id="research")

        store.delete_after_find = True
        with pytest.raises(ConflictError, match="文档已被删除"):
            service.prepare(str(path), corpus_id="research")
        # 条件写返回 False：既未复活行，也未被 UPSERT 重新插入。
        assert store.get_document(doc_id) is None
        assert store.count_documents("research") == 0
    finally:
        store.close()


class DeleteOnParsingUpdateStore(SqliteStore):
    """update_document_if_exists 命中 victim 时先删除行（模拟 get 后写前删除）。"""

    def __init__(self, db_path: str) -> None:
        super().__init__(db_path)
        self.victim: str | None = None

    def update_document_if_exists(self, doc: Document) -> bool:
        if self.victim is not None and doc.id == self.victim:
            self.victim = None
            self._execute("DELETE FROM documents WHERE id = ?", (doc.id,))
        return super().update_document_if_exists(doc)


def test_process_returns_without_parsing_when_row_deleted_before_parsing_write(
    tmp_path,
) -> None:
    loader = FakeLoader()
    store = DeleteOnParsingUpdateStore(str(tmp_path / "finrag.db"))
    service = _service(store, loader)
    try:
        path = tmp_path / "解析前删除.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.prepare(str(path), corpus_id="research")

        store.victim = doc_id
        service.process(doc_id)  # 条件写 False：warning + return，不抛错
        assert loader.calls == 0, "行已被删除时不得再解析"
        assert store.get_document(doc_id) is None
        assert store.count_chunks("research") == 0
    finally:
        store.close()


def test_ingest_raises_when_document_deleted_between_prepare_and_process(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = FakeLoader()
    store = SqliteStore(str(tmp_path / "finrag.db"))
    service = _service(store, loader)
    try:
        path = tmp_path / "幽灵.txt"
        path.write_text(_TEXT, encoding="utf-8")

        original_prepare = service.prepare

        def _prepare_then_delete(*args, **kwargs):
            doc_id = original_prepare(*args, **kwargs)
            store.delete_document(doc_id)
            return doc_id

        monkeypatch.setattr(service, "prepare", _prepare_then_delete)
        with pytest.raises(IngestError, match="接入过程中已被删除"):
            service.ingest(str(path), corpus_id="research")
        assert store.count_documents() == 0
        assert loader.calls == 0
    finally:
        store.close()


def _resolve_and_delete_during_write(service, store, document_id: str) -> str:
    """模拟 get 之后行被删除：条件写先删行再返回 False。"""
    original = store.update_document_if_exists

    def _delete_then_false(doc: Document) -> bool:
        store._execute("DELETE FROM documents WHERE id = ?", (doc.id,))
        return False

    store.update_document_if_exists = _delete_then_false  # type: ignore[method-assign]
    try:
        result = service.resolve_interrupted(document_id)
    finally:
        store.update_document_if_exists = original  # type: ignore[method-assign]
    assert store.get_document(document_id) is None
    return result


def test_resolve_interrupted_returns_missing_when_row_deleted_during_write(
    tmp_path,
) -> None:
    loader = FakeLoader()
    store = SqliteStore(str(tmp_path / "finrag.db"))
    service = _service(store, loader)
    try:
        path = tmp_path / "中断.txt"
        path.write_text(_TEXT, encoding="utf-8")

        # 分支一：首次接入（无 attempt）parsing → failed 写回。
        first_id = service.prepare(str(path), corpus_id="research")
        store.update_parse_status(first_id, ParseStatus.PARSING)
        assert _resolve_and_delete_during_write(service, store, first_id) == "missing"

        # 分支二：重提（attempt 非 committing）parsing → base_status 写回。
        second_id = service.ingest(str(path), corpus_id="research")
        service.prepare(str(path), corpus_id="research")
        store.update_parse_status(second_id, ParseStatus.PARSING)
        assert _resolve_and_delete_during_write(service, store, second_id) == "missing"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# P2-1：删除是最终态（原子条件删行 + 先删行后删索引）
# ---------------------------------------------------------------------------
class StaleGuardStore(SqliteStore):
    """首次 get_document 返回陈旧 indexed 快照（DB 实际已是 PENDING）。

    模拟 CorpusService 守卫读到 indexed 之后、条件删行之前，重提把行置为
    PENDING 的窗口。
    """

    def __init__(self, db_path: str) -> None:
        super().__init__(db_path)
        self.stale_snapshot: Document | None = None
        self.stale_once = False

    def get_document(self, document_id: str) -> Document | None:
        doc = super().get_document(document_id)
        if self.stale_once:
            self.stale_once = False
            return self.stale_snapshot
        return doc


def test_delete_conflicts_when_guard_snapshot_stale_and_row_now_pending(
    tmp_path,
) -> None:
    loader = FakeLoader()
    store = StaleGuardStore(str(tmp_path / "finrag.db"))
    service = _service(store, loader)
    try:
        path = tmp_path / "删除竞态.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.ingest(str(path), corpus_id="research")
        chunk_count = store.count_chunks("research")
        assert chunk_count > 0
        stale = store.get_document(doc_id)
        assert stale is not None and stale.parse_status is ParseStatus.INDEXED

        # 重提把行实际置为 PENDING；删除方仍拿着 indexed 的陈旧快照通过守卫。
        service.prepare(str(path), corpus_id="research")
        store.stale_snapshot = stale
        store.stale_once = True
        corpus = CorpusService(
            store=store, indexer=service.indexer, audit_logger=store
        )
        with pytest.raises(ConflictError, match="状态已变化"):
            corpus.delete_document(doc_id)

        # 删除让位：行仍是重提中的 PENDING，行与切片均保留且可检索。
        doc = store.get_document(doc_id)
        assert doc is not None and doc.parse_status is ParseStatus.PENDING
        assert store.count_chunks("research") == chunk_count
        assert service.indexer.allowed_chunk_ids(ACCESS) != set()
        assert service.indexer.search_bm25("营业收入", top_k=10, access=ACCESS)
    finally:
        store.close()


def test_delete_document_clears_chunks_stats_and_memory(tmp_path) -> None:
    loader = FakeLoader()
    store = SqliteStore(str(tmp_path / "finrag.db"))
    service = _service(store, loader)
    try:
        path = tmp_path / "删除统计.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.ingest(str(path), corpus_id="research")
        assert store.count_chunks("research") > 0
        before = store.index_stats("research")
        assert before is not None
        assert before.doc_count == 1 and before.chunk_count > 0

        corpus = CorpusService(
            store=store, indexer=service.indexer, audit_logger=store
        )
        corpus.delete_document(doc_id, user_id="admin")

        assert store.get_document(doc_id) is None
        # 先删行后删索引：统计按 corpus 刷新，doc_count/chunk_count 均归零。
        stats = store.index_stats("research")
        assert stats is not None
        assert stats.doc_count == 0 and stats.chunk_count == 0
        assert store.count_chunks("research") == 0
        assert service.indexer.allowed_chunk_ids(ACCESS) == set()
        assert service.indexer.search_bm25("营业收入", top_k=10, access=ACCESS) == []
    finally:
        store.close()


def test_hybrid_index_filters_expired_and_future_documents(tmp_path) -> None:
    """R-06：未生效/已过期文档不得被本地索引召回。"""
    from datetime import date, timedelta

    from finrag_saturn.types import Chunk

    today = date.today()
    store = SqliteStore(str(tmp_path / "validity.db"))
    index = HybridIndex(store=store)
    try:
        docs = {
            "current": Document(
                id="current",
                corpus_id="research",
                title="现行",
                source_uri="s/current.txt",
                format="txt",
                data_level=DataLevel.INTERNAL,
            ),
            "expired": Document(
                id="expired",
                corpus_id="research",
                title="过期",
                source_uri="s/expired.txt",
                format="txt",
                data_level=DataLevel.INTERNAL,
                expiry_date=(today - timedelta(days=1)).isoformat(),
            ),
            "future": Document(
                id="future",
                corpus_id="research",
                title="未生效",
                source_uri="s/future.txt",
                format="txt",
                data_level=DataLevel.INTERNAL,
                effective_date=(today + timedelta(days=1)).isoformat(),
            ),
        }
        for doc in docs.values():
            store.save_document(doc)
        index.upsert(
            [
                Chunk(id=f"c-{doc_id}", doc_id=doc_id, seq=0, text="营业收入12.5亿元")
                for doc_id in docs
            ]
        )
        hits = index.search_bm25("营业收入", top_k=10, access=ACCESS)
        assert [hit.chunk.doc_id for hit in hits] == ["current"]
    finally:
        store.close()


def test_hybrid_index_respects_pairwise_grants(tmp_path) -> None:
    """本地索引必须按 (corpus, level) 成对过滤，不能语料×分级笛卡尔积。"""
    from finrag_saturn.types import Chunk

    store = SqliteStore(str(tmp_path / "pairs.db"))
    index = HybridIndex(store=store)
    try:
        research = Document(
            id="d-research",
            corpus_id="research",
            title="研报",
            source_uri="s/research.txt",
            format="txt",
            data_level=DataLevel.INTERNAL,
        )
        deal = Document(
            id="d-deal",
            corpus_id="deal",
            title="交易",
            source_uri="s/deal.txt",
            format="txt",
            data_level=DataLevel.SENSITIVE,
        )
        for doc in (research, deal):
            store.save_document(doc)
        index.upsert(
            [
                Chunk(id="c-research", doc_id="d-research", seq=0, text="营业收入12.5亿元"),
                Chunk(id="c-deal", doc_id="d-deal", seq=0, text="营业收入12.5亿元"),
            ]
        )
        pair_access = AccessFilter(
            allowed_pairs=frozenset({("research", DataLevel.INTERNAL)})
        )
        hits = index.search_bm25("营业收入", top_k=5, access=pair_access)
        assert [hit.chunk.doc_id for hit in hits] == ["d-research"]
    finally:
        store.close()


def test_hybrid_index_skips_chunks_without_document_after_crash(tmp_path) -> None:
    """删除在「删文档行→清索引」之间崩溃：重启后不得继续召回孤儿切片。"""
    from finrag_saturn.types import Chunk

    store = SqliteStore(str(tmp_path / "orphan.db"))
    index = HybridIndex(store=store)
    try:
        doc = Document(
            id="d1",
            corpus_id="research",
            title="三季报",
            source_uri="s/三季报.txt",
            format="txt",
            data_level=DataLevel.INTERNAL,
        )
        store.save_document(doc)
        index.upsert(
            [Chunk(id="c1", doc_id="d1", seq=0, text="营业收入12.5亿元")]
        )
        assert index.search_bm25("营业收入", top_k=5, access=ACCESS)

        # 模拟 CorpusService 删除顺序：先删文档行，未及清理索引即崩溃。
        store._execute("DELETE FROM documents WHERE id = ?", ("d1",))

        reloaded = HybridIndex(store=store)
        assert reloaded.search_bm25("营业收入", top_k=5, access=ACCESS) == []
    finally:
        store.close()


class FailAfterWriteIndex(HybridIndex):
    """upsert 成功写完切片后抛 ProviderError（模拟提交半失败）。"""

    def __init__(self, *, store: SqliteStore) -> None:
        super().__init__(store=store)
        self.fail_next = False

    def upsert(self, chunks):
        stats = super().upsert(chunks)
        if self.fail_next:
            self.fail_next = False
            raise ProviderError("模拟提交写入后失败")
        return stats


def test_commit_failure_cleans_partial_chunks_and_stats(tmp_path) -> None:
    loader = FakeLoader()
    store = SqliteStore(str(tmp_path / "finrag.db"))
    indexer = FailAfterWriteIndex(store=store)
    service = _service(store, loader, indexer=indexer)
    try:
        path = tmp_path / "提交失败.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.prepare(str(path), corpus_id="research")
        indexer.fail_next = True
        with pytest.raises(IngestError, match="模拟提交写入后失败"):
            service.process(doc_id)

        doc = store.get_document(doc_id)
        assert doc is not None and doc.parse_status is ParseStatus.FAILED
        assert doc.meta["error_type"] == "ProviderError"
        # failed 内容不得可检索：DB 切片、内存/BM25、统计全部清理。
        assert store.count_chunks("research") == 0
        assert indexer.allowed_chunk_ids(ACCESS) == set()
        assert indexer.search_bm25("营业收入", top_k=10, access=ACCESS) == []
        stats = store.index_stats("research")
        assert stats is not None and stats.chunk_count == 0
    finally:
        store.close()
