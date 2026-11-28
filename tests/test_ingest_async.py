"""异步接入（202 + status 轮询、单 worker、去重、失败可见、重启恢复）。

全部使用假 Loader，禁止触发真实 PDF 解析；等待用 runner.wait/Event，不用长 sleep。
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from finrag_saturn.adapters.parsers.ofd import OfdLoader
from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import IngestError, ProviderError
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.services.ingest_runner import IngestRunner
from finrag_saturn.services.ingest_service import IngestService
from finrag_saturn.types import (
    AccessFilter,
    ChunkPolicy,
    DataLevel,
    Document,
    ParseStatus,
)

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
)
PASSWORD = "Str0ng-Passw0rd!"


class FakeChat:
    def chat(self, messages, *, stream: bool = False):
        return "营业收入为12.5亿元[1]。"


def _fake_document(source: str | Path, meta: dict | None) -> Document:
    """模拟 Loader：读文件为正文，并遵循 build_document 的 meta 合并顺序。"""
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


class FastLoader:
    formats = frozenset({"txt"})

    def __init__(self) -> None:
        self.calls = 0

    def load(self, source, *, meta: dict | None = None) -> Document:
        self.calls += 1
        return _fake_document(source, meta)


class GateLoader(FastLoader):
    """首次 load 阻塞在 gate 上，用于验证响应速度、状态时序与去重。"""

    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.gate = threading.Event()

    def load(self, source, *, meta: dict | None = None) -> Document:
        self.calls += 1
        self.started.set()
        if not self.gate.wait(5.0):
            raise RuntimeError("测试 gate 超时")
        return _fake_document(source, meta)


class FailingLoader(FastLoader):
    def load(self, source, *, meta: dict | None = None) -> Document:
        self.calls += 1
        raise RuntimeError("模拟解析失败")


class TocMetaLoader(FastLoader):
    """可按次写 skipped_toc_lines 的 Loader：验证重提清理陈旧解析产物。"""

    def __init__(self) -> None:
        super().__init__()
        self.skip_toc = 0
        self.last_meta: dict | None = None

    def load(self, source, *, meta: dict | None = None) -> Document:
        self.calls += 1
        self.last_meta = dict(meta or {})
        doc = _fake_document(source, meta)
        if self.skip_toc:
            doc.meta["skipped_toc_lines"] = self.skip_toc
        return doc


class ToggleLoader(FastLoader):
    """可切换失败与标题的 Loader：验证重提失败回滚与标题优先级。"""

    def __init__(self) -> None:
        super().__init__()
        self.fail = False
        self.title_override: str | None = None
        self.last_meta: dict | None = None

    def load(self, source, *, meta: dict | None = None) -> Document:
        self.calls += 1
        self.last_meta = dict(meta or {})
        if self.fail:
            raise RuntimeError("模拟重提解析失败")
        doc = _fake_document(source, meta)
        if self.title_override is not None:
            doc.title = self.title_override
        return doc


def _registry(loader) -> LoaderRegistry:
    registry = LoaderRegistry()
    registry.register(loader)
    registry.register(OfdLoader())
    return registry


def _direct_service(
    tmp_path: Path, loader
) -> tuple[SqliteStore, IngestService]:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    service = IngestService(
        loaders=_registry(loader),
        chunker=FixedWindowChunker(
            ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
        ),
        indexer=HybridIndex(store=store),
        store=store,
        audit_logger=store,
    )
    return store, service


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()["token"]


@contextmanager
def _api(tmp_path: Path, loader):
    """构建真实容器后替换 ingest/runner（假 Loader），API 路由仍走真实依赖。"""
    settings = Settings(
        db_path=str(tmp_path / "finrag.db"),
        data_dir=str(tmp_path / "data"),
        env="dev",
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
        storage_backend="local",
        storage_local_root=str(tmp_path / "objects"),
        upload_temp_dir=str(tmp_path / "tmp"),
    )
    container = build_container(settings, chat=FakeChat(), embedder=None)
    service = IngestService(
        loaders=_registry(loader),
        chunker=FixedWindowChunker(
            ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
        ),
        indexer=container.index,
        store=container.store,
        audit_logger=container.store,
        storage=container.storage,
        temp_dir=str(tmp_path / "tmp"),
    )
    runner = IngestRunner(service)
    container.ingest = service
    container.ingest_runner = runner
    container.store.set_password("admin", hash_password(PASSWORD))

    app = create_app()
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        token = _login(client)
        try:
            yield client, container, runner, {"Authorization": f"Bearer {token}"}
        finally:
            runner.shutdown()
    container.store.close()


def _post_async(client, headers, source_path: Path, **extra):
    response = client.post(
        "/api/v1/documents/async",
        json={"source_uri": str(source_path), "corpus_id": "research", **extra},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    return response


def _post_sync(client, headers, source_path: Path, **extra):
    return client.post(
        "/api/v1/documents",
        json={"source_uri": str(source_path), "corpus_id": "research", **extra},
        headers=headers,
    )


def _bm25_hits(container, query: str):
    return container.index.search_bm25(
        query,
        top_k=3,
        access=AccessFilter(
            allowed_corpuses=frozenset({"research"}),
            allowed_levels=frozenset({DataLevel.INTERNAL}),
        ),
    )


def _status(client, headers, document_id: str) -> dict:
    response = client.get(
        f"/api/v1/documents/{document_id}/status", headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def _wait_terminal(client, headers, runner, document_id: str, timeout: float = 5.0):
    assert runner.wait(document_id, timeout), f"接入未在 {timeout}s 内进入终态"
    return _status(client, headers, document_id)


# ---------------------------------------------------------------------------
# API 异步端点
# ---------------------------------------------------------------------------
def test_async_endpoint_returns_202_fast_and_indexes(tmp_path) -> None:
    loader = GateLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")

        started = time.monotonic()
        response = _post_async(client, headers, path)
        elapsed = time.monotonic() - started
        body = response.json()

        # 慢 Loader 阻塞时仍应立即返回，解析在后台。
        assert elapsed < 2.0, f"异步提交耗时 {elapsed:.2f}s"
        assert body["parse_status"] == "pending"
        assert body["deduplicated"] is False
        assert response.headers["location"] == (
            f"/api/v1/documents/{body['id']}/status"
        )

        # parsing 必须在 loader.load 之前落库。
        assert loader.started.wait(2.0), "后台 worker 未开始解析"
        mid = _status(client, headers, body["id"])
        assert mid["parse_status"] == "parsing"

        loader.gate.set()
        final = _wait_terminal(client, headers, runner, body["id"])
        assert final["parse_status"] == "indexed"
        assert final["version"] == 1
        assert container.store.count_chunks("research") > 0
        # 管理端完成卡需要切片数/页数（TXT 无页数，page_count 为 None）。
        assert final["chunk_count"] == container.store.count_chunks("research")
        assert final["page_count"] is None
        actions = {event.action for event in container.store.query(limit=50)}
        assert "DOC_UPLOAD" in actions


def test_inflight_duplicate_submits_parse_once(tmp_path) -> None:
    loader = GateLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")

        first = _post_async(client, headers, path).json()
        assert loader.started.wait(2.0)
        second = _post_async(client, headers, path).json()

        assert first["deduplicated"] is False
        assert second["deduplicated"] is True
        assert second["id"] == first["id"]

        loader.gate.set()
        final = _wait_terminal(client, headers, runner, first["id"])
        assert final["parse_status"] == "indexed"
        assert final["version"] == 1
        assert loader.calls == 1
        assert container.store.count_documents("research") == 1


def test_resubmit_after_terminal_bumps_version(tmp_path) -> None:
    loader = FastLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")

        first = _post_async(client, headers, path).json()
        assert _wait_terminal(client, headers, runner, first["id"])[
            "parse_status"
        ] == "indexed"
        chunk_count = container.store.count_chunks("research")

        second = _post_async(client, headers, path).json()
        assert second["deduplicated"] is False
        assert second["id"] == first["id"]
        final = _wait_terminal(client, headers, runner, first["id"])
        assert final["version"] == 2
        assert container.store.count_chunks("research") == chunk_count
        assert loader.calls == 2


def test_failure_status_exposes_error(tmp_path) -> None:
    loader = FailingLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "坏文件.txt"
        path.write_text(_TEXT, encoding="utf-8")

        body = _post_async(client, headers, path).json()
        final = _wait_terminal(client, headers, runner, body["id"])
        assert final["parse_status"] == "failed"
        assert final["error_type"] == "RuntimeError"
        assert "模拟解析失败" in final["error"]


def test_async_ofd_rejected_without_pending_row(tmp_path) -> None:
    with _api(tmp_path, FastLoader()) as (client, container, runner, headers):
        response = client.post(
            "/api/v1/documents/async",
            json={"source_uri": "missing.ofd", "corpus_id": "research"},
            headers=headers,
        )
        assert response.status_code == 400
        assert response.json()["code"] == "UnsupportedFormatError"
        assert container.store.count_documents() == 0


def test_async_file_id_flow(tmp_path) -> None:
    loader = FastLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        uploaded = client.post(
            "/api/v1/files",
            files={"file": ("三季报.txt", _TEXT.encode("utf-8"), "text/plain")},
            headers=headers,
        )
        assert uploaded.status_code == 200, uploaded.text
        file_id = uploaded.json()["file_id"]

        response = client.post(
            "/api/v1/documents/async",
            json={"file_id": file_id, "corpus_id": "research"},
            headers=headers,
        )
        assert response.status_code == 202, response.text
        document_id = response.json()["id"]
        final = _wait_terminal(client, headers, runner, document_id)
        assert final["parse_status"] == "indexed"
        assert final["file_id"] == file_id
        assert final["sha256"] == uploaded.json()["sha256"]
        # 管理端依赖 original_name 识别同名重复上传。
        assert final["original_name"] == "三季报.txt"
        # 完成卡指标：切片数必须随状态返回。
        assert final["chunk_count"] == container.store.count_chunks("research")
        listed = client.get("/api/v1/documents", headers=headers)
        assert listed.status_code == 200
        row = next(item for item in listed.json() if item["id"] == document_id)
        assert row["original_name"] == "三季报.txt"
        assert row["chunk_count"] == final["chunk_count"]
        doc = container.store.get_document(document_id)
        assert doc is not None
        assert doc.title == "三季报"
        assert doc.meta["filename"] == "三季报.txt"


def test_sync_endpoint_regression(tmp_path) -> None:
    loader = FastLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        response = client.post(
            "/api/v1/documents",
            json={"source_uri": str(path), "corpus_id": "research"},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["parse_status"] == "indexed"
        assert loader.calls == 1


def test_sync_failure_still_raises_and_marks_failed(tmp_path) -> None:
    loader = FailingLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "坏文件.txt"
        path.write_text(_TEXT, encoding="utf-8")
        response = client.post(
            "/api/v1/documents",
            json={"source_uri": str(path), "corpus_id": "research"},
            headers=headers,
        )
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "IngestError"
        docs = container.store.list_documents(corpus_id="research")
        assert len(docs) == 1 and docs[0].parse_status is ParseStatus.FAILED
        assert docs[0].meta["error_type"] == "RuntimeError"


# ---------------------------------------------------------------------------
# 启动恢复（runner 直测）
# ---------------------------------------------------------------------------
def test_resubmit_parse_failure_keeps_old_version_chunks_and_recovery(
    tmp_path,
) -> None:
    loader = ToggleLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        first = _post_async(client, headers, path).json()
        final = _wait_terminal(client, headers, runner, first["id"])
        assert final["parse_status"] == "indexed"
        assert final["version"] == 1
        chunk_count = container.store.count_chunks("research")
        assert chunk_count > 0

        loader.fail = True
        second = _post_async(client, headers, path).json()
        assert second["id"] == first["id"]
        assert second["deduplicated"] is False
        failed = _wait_terminal(client, headers, runner, first["id"])
        # 解析阶段失败：恢复 indexed，旧版本/标题/切片不变，错误可查。
        assert failed["parse_status"] == "indexed"
        assert failed["version"] == 1
        assert failed["title"] == "三季报"
        assert failed["error_type"] == "RuntimeError"
        assert "模拟重提解析失败" in failed["error"]
        assert container.store.count_chunks("research") == chunk_count
        doc = container.store.get_document(first["id"])
        assert doc is not None and doc.title == "三季报"
        assert doc.meta["_ingest"]["attempt"]["status"] == "failed"
        hits = _bm25_hits(container, "营业收入")
        assert hits and hits[0].chunk.doc_id == first["id"]

        # 再次成功：版本 +1，错误与 attempt 清除，切片数仍一致。
        loader.fail = False
        third = _post_async(client, headers, path).json()
        assert third["id"] == first["id"]
        recovered = _wait_terminal(client, headers, runner, first["id"])
        assert recovered["parse_status"] == "indexed"
        assert recovered["version"] == 2
        assert recovered["error"] is None
        assert recovered["error_type"] is None
        assert container.store.count_chunks("research") == chunk_count
        doc = container.store.get_document(first["id"])
        assert doc is not None and "attempt" not in doc.meta["_ingest"]
        assert loader.calls == 3


def test_resubmit_title_priority_and_explicit_after_success(tmp_path) -> None:
    loader = ToggleLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")

        first = _post_async(client, headers, path, title="自定义标题").json()
        assert _wait_terminal(client, headers, runner, first["id"])["title"] == (
            "自定义标题"
        )

        # 重提不传标题：旧显式标题保留；失败时本次解析标题也不生效。
        loader.fail = True
        loader.title_override = "解析标题"
        _post_async(client, headers, path)
        failed = _wait_terminal(client, headers, runner, first["id"])
        assert failed["parse_status"] == "indexed"
        assert failed["version"] == 1
        assert failed["title"] == "自定义标题"

        loader.fail = False
        _post_async(client, headers, path)
        second = _wait_terminal(client, headers, runner, first["id"])
        assert second["version"] == 2
        assert second["title"] == "自定义标题"

        # 本次新显式标题：失败不生效，成功后才生效。
        loader.fail = True
        _post_async(client, headers, path, title="新标题")
        failed = _wait_terminal(client, headers, runner, first["id"])
        assert failed["version"] == 2
        assert failed["title"] == "自定义标题"

        loader.fail = False
        _post_async(client, headers, path, title="新标题")
        third = _wait_terminal(client, headers, runner, first["id"])
        assert third["version"] == 3
        assert third["title"] == "新标题"

        # 旧为自动标题时允许本次解析标题更新。
        auto_path = tmp_path / "年报.txt"
        auto_path.write_text(_TEXT, encoding="utf-8")
        loader.title_override = None
        auto_first = _post_async(client, headers, auto_path).json()
        assert _wait_terminal(client, headers, runner, auto_first["id"])["title"] == (
            "年报"
        )
        loader.title_override = "解析标题A"
        _post_async(client, headers, auto_path)
        auto_second = _wait_terminal(client, headers, runner, auto_first["id"])
        assert auto_second["version"] == 2
        assert auto_second["title"] == "解析标题A"


def test_recover_attempt_aware(tmp_path) -> None:
    store, service = _direct_service(tmp_path, FastLoader())
    runner = IngestRunner(service)
    try:
        path = tmp_path / "重提.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.ingest(str(path), corpus_id="research")
        doc = store.get_document(doc_id)
        assert doc is not None and doc.version == 1
        chunk_count = store.count_chunks("research")
        base_title = doc.title

        # PENDING 重提：重新入队，成功后才 +1。
        service.prepare(str(path), corpus_id="research")
        pending = store.get_document(doc_id)
        assert pending is not None
        assert pending.parse_status is ParseStatus.PENDING
        assert pending.version == 1
        assert runner.recover() == [doc_id]
        assert runner.wait(doc_id, 5.0)
        doc = store.get_document(doc_id)
        assert doc is not None
        assert doc.parse_status is ParseStatus.INDEXED and doc.version == 2

        # PARSING 且 attempt 非 committing：恢复基准 indexed，旧切片保留。
        service.prepare(str(path), corpus_id="research")
        store.update_parse_status(doc_id, ParseStatus.PARSING)
        assert runner.recover() == []
        doc = store.get_document(doc_id)
        assert doc is not None
        assert doc.parse_status is ParseStatus.INDEXED
        assert doc.version == 2
        assert doc.title == base_title
        assert doc.meta["error"] == "服务重启中断"
        assert doc.meta["error_type"] == "IngestInterrupted"
        assert doc.meta["_ingest"]["attempt"]["status"] == "failed"
        assert store.count_chunks("research") == chunk_count

        # INDEXING 中断：旧切片可能已删、新切片可能半写入，只能 failed 并清理。
        service.prepare(str(path), corpus_id="research")
        store.update_parse_status(doc_id, ParseStatus.INDEXING)
        runner.recover()
        doc = store.get_document(doc_id)
        assert doc is not None and doc.parse_status is ParseStatus.FAILED
        assert doc.meta["error"] == "服务重启中断"
        assert store.count_chunks("research") == 0
        assert service.indexer.allowed_chunk_ids(
            AccessFilter(
                allowed_corpuses=frozenset({"research"}),
                allowed_levels=frozenset({DataLevel.INTERNAL}),
            )
        ) == set()
        stats = store.index_stats("research")
        assert stats is not None and stats.chunk_count == 0

        # attempt.status=committing 的 PARSING：同样只能 failed。
        service.prepare(str(path), corpus_id="research")
        doc = store.get_document(doc_id)
        assert doc is not None
        doc.meta["_ingest"]["attempt"]["status"] = "committing"
        store.save_document(doc)
        store.update_parse_status(doc_id, ParseStatus.PARSING)
        runner.recover()
        doc = store.get_document(doc_id)
        assert doc is not None and doc.parse_status is ParseStatus.FAILED
        assert doc.meta["_ingest"]["attempt"]["status"] == "failed"
    finally:
        runner.shutdown()
        store.close()


def test_recover_indexing_interruption_cleans_old_chunks(tmp_path) -> None:
    """重启时处于 indexing 的文档置 failed，并清理可能残留的切片与统计。"""
    store, service = _direct_service(tmp_path, FastLoader())
    runner = IngestRunner(service)
    try:
        path = tmp_path / "中断清理.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.ingest(str(path), corpus_id="research")
        assert store.count_chunks("research") > 0

        # 重提并把行置为 INDEXING（模拟进程在提交阶段中断）。
        service.prepare(str(path), corpus_id="research")
        store.update_parse_status(doc_id, ParseStatus.INDEXING)
        assert runner.recover() == []

        doc = store.get_document(doc_id)
        assert doc is not None and doc.parse_status is ParseStatus.FAILED
        assert doc.meta["error_type"] == "IngestInterrupted"
        access = AccessFilter(
            allowed_corpuses=frozenset({"research"}),
            allowed_levels=frozenset({DataLevel.INTERNAL}),
        )
        assert store.count_chunks("research") == 0
        assert service.indexer.allowed_chunk_ids(access) == set()
        assert service.indexer.search_bm25("营业收入", top_k=10, access=access) == []
        stats = store.index_stats("research")
        assert stats is not None and stats.chunk_count == 0
    finally:
        runner.shutdown()
        store.close()


def test_sync_and_async_share_single_worker_dedupe(tmp_path) -> None:
    loader = GateLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")

        async_body = _post_async(client, headers, path).json()
        assert loader.started.wait(2.0), "后台 worker 未开始解析"

        results: list = []

        def _sync_call() -> None:
            results.append(_post_sync(client, headers, path))

        thread = threading.Thread(target=_sync_call)
        thread.start()
        time.sleep(0.3)  # 等待同步请求进入同一在飞任务（解析仍被 gate 阻塞）
        loader.gate.set()
        thread.join(5.0)
        assert not thread.is_alive(), "同步请求未在 gate 释放后返回"

        response = results[0]
        assert response.status_code == 200, response.text
        sync_body = response.json()
        assert sync_body["id"] == async_body["id"]
        assert sync_body["parse_status"] == "indexed"
        assert sync_body["version"] == 1
        assert loader.calls == 1
        assert container.store.count_documents("research") == 1

        # 终态后重提：版本单调递增（不同步回退）。
        second = _post_async(client, headers, path).json()
        final = _wait_terminal(client, headers, runner, async_body["id"])
        assert second["id"] == async_body["id"]
        assert final["version"] == 2
        assert loader.calls == 2


def test_sync_resubmit_failure_returns_400_and_keeps_indexed(tmp_path) -> None:
    loader = ToggleLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        first = _post_sync(client, headers, path)
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["parse_status"] == "indexed" and body["version"] == 1
        chunk_count = container.store.count_chunks("research")

        loader.fail = True
        failed = _post_sync(client, headers, path)
        assert failed.status_code == 400, failed.text
        assert failed.json()["code"] == "IngestError"
        doc = container.store.get_document(body["id"])
        assert doc is not None
        assert doc.parse_status is ParseStatus.INDEXED
        assert doc.version == 1
        assert doc.meta["error_type"] == "RuntimeError"
        assert container.store.count_chunks("research") == chunk_count


# ---------------------------------------------------------------------------
# 提交阶段失败：重提旧版本快照恢复（提交非原子的补偿）
# ---------------------------------------------------------------------------
def test_resubmit_commit_failure_restores_old_version(tmp_path, monkeypatch) -> None:
    loader = FastLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        first = _post_async(client, headers, path).json()
        assert _wait_terminal(client, headers, runner, first["id"])[
            "parse_status"
        ] == "indexed"
        old_chunks = {
            chunk.id: chunk.text for chunk in _chunks_of(container, first["id"])
        }
        assert old_chunks
        old_count = container.store.count_chunks("research")

        # 新版本正文与旧版本完全不同，便于校验恢复与替换两个方向。
        path.write_text("风险提示：公司新增银行授信额度五亿元。", encoding="utf-8")
        original_upsert = container.index.upsert
        calls = {"n": 0}

        def _fail_once(chunks):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ProviderError("模拟提交写入失败")
            return original_upsert(chunks)

        monkeypatch.setattr(container.index, "upsert", _fail_once)

        _post_async(client, headers, path)
        failed = _wait_terminal(client, headers, runner, first["id"])
        # 提交失败：旧版本恢复并可检索，文档回到 INDEXED + 基准版本，错误可查。
        assert failed["parse_status"] == "indexed"
        assert failed["version"] == 1
        assert failed["error_type"] == "ProviderError"
        assert "模拟提交写入失败" in failed["error"]
        doc = container.store.get_document(first["id"])
        assert doc is not None
        assert doc.meta["_ingest"]["attempt"]["status"] == "failed"
        assert container.store.count_chunks("research") == old_count
        restored = {
            chunk.id: chunk.text for chunk in _chunks_of(container, first["id"])
        }
        assert restored == old_chunks
        assert _bm25_hits(container, "营业收入")
        assert _bm25_hits(container, "授信额度") == []

        # 再成功重提：版本 +1，索引替换为新版本，旧正文不再可检索。
        _post_async(client, headers, path)
        done = _wait_terminal(client, headers, runner, first["id"])
        assert done["parse_status"] == "indexed"
        assert done["version"] == 2
        assert done["error"] is None and done["error_type"] is None
        assert calls["n"] == 3  # 1 次失败提交 + 1 次快照恢复 + 1 次成功提交
        new_chunks = _chunks_of(container, first["id"])
        assert new_chunks and all("授信额度" in c.text for c in new_chunks)
        assert not any("营业收入" in c.text for c in new_chunks)
        assert _bm25_hits(container, "授信额度")
        assert _bm25_hits(container, "营业收入") == []


def test_commit_failure_restores_chunks_with_base_version(tmp_path) -> None:
    """恢复旧快照时不得沿用失败 attempt 的新版本号。

    分布式索引按 PG chunk.doc_version 与 documents.version 过滤；若恢复的
    旧切片被盖上 base+1，文档会显示 indexed 但全部切片不可检索。
    """
    loader = FastLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        first = _post_async(client, headers, path).json()
        assert _wait_terminal(client, headers, runner, first["id"])[
            "version"
        ] == 1
        base_doc = container.store.get_document(first["id"])
        base_version = base_doc.version
        base_artifacts = {
            key: base_doc.meta.get(key)
            for key in ("text", "blocks", "chunk_count", "chunk_audit", "page_count")
        }

        path.write_text("风险提示：公司新增银行授信额度五亿元。", encoding="utf-8")
        inner = container.ingest.indexer
        stamped: dict[str, int] = {}
        inner_upsert = inner.upsert

        class _VersionTrackingIndex:
            def upsert(self, chunks):
                raise AssertionError("由 _fail_once/_restore 覆盖")

            def __getattr__(self, name):
                return getattr(inner, name)

        tracking = _VersionTrackingIndex()
        calls = {"n": 0}

        def _restore(chunks):
            doc = container.store.get_document(chunks[0].doc_id)
            stats = inner_upsert(chunks)
            for chunk in chunks:
                stamped[chunk.id] = doc.version if doc is not None else -1
            return stats

        def _fail_once(chunks):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ProviderError("模拟提交写入失败")
            return _restore(chunks)

        tracking.upsert = _fail_once  # type: ignore[method-assign]
        container.ingest.indexer = tracking

        _post_async(client, headers, path)
        failed = _wait_terminal(client, headers, runner, first["id"])
        assert failed["parse_status"] == "indexed"
        assert failed["version"] == base_version
        assert stamped, "应发生一次旧快照恢复写入"
        assert set(stamped.values()) == {base_version}
        restored_doc = container.store.get_document(first["id"])
        for key, value in base_artifacts.items():
            assert restored_doc.meta.get(key) == value, f"解析产物未回滚：{key}"


def test_resubmit_commit_and_restore_failure_marks_failed(
    tmp_path, monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    loader = FastLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        first = _post_async(client, headers, path).json()
        assert _wait_terminal(client, headers, runner, first["id"])["version"] == 1

        def _always_fail(chunks):
            raise ProviderError("模拟提交与恢复均失败")

        monkeypatch.setattr(container.index, "upsert", _always_fail)
        path.write_text("风险提示：公司新增银行授信额度五亿元。", encoding="utf-8")
        with caplog.at_level(
            logging.ERROR, logger="finrag_saturn.services.ingest_service"
        ):
            _post_async(client, headers, path)
            failed = _wait_terminal(client, headers, runner, first["id"])
        # 恢复本身失败必须显式：FAILED + restore_error + error 日志，不静默。
        assert failed["parse_status"] == "failed"
        assert failed["error_type"] == "ProviderError"
        assert "旧版本恢复失败" in failed["error"]
        assert "恢复旧版本索引失败" in caplog.text
        doc = container.store.get_document(first["id"])
        assert doc is not None
        assert doc.meta["restore_error"] == "模拟提交与恢复均失败"
        assert doc.meta["_ingest"]["attempt"]["status"] == "failed"
        # 恢复失败后不得留下半恢复切片：FAILED 状态与空索引保持一致。
        assert container.store.count_chunks("research") == 0
        assert _bm25_hits(container, "营业收入") == []
        stats = container.store.index_stats("research")
        assert stats is not None and stats.chunk_count == 0


# ---------------------------------------------------------------------------
# 在飞删除守卫与提交阶段防复活
# ---------------------------------------------------------------------------
def test_delete_inflight_document_returns_409_then_ok_after_indexed(tmp_path) -> None:
    loader = GateLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        body = _post_async(client, headers, path).json()
        assert loader.started.wait(2.0), "后台 worker 未开始解析"

        blocked = client.delete(
            f"/api/v1/documents/{body['id']}", headers=headers
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["code"] == "ConflictError"
        assert "parsing" in blocked.json()["message"]
        assert container.store.get_document(body["id"]) is not None

        loader.gate.set()
        final = _wait_terminal(client, headers, runner, body["id"])
        assert final["parse_status"] == "indexed"

        deleted = client.delete(
            f"/api/v1/documents/{body['id']}", headers=headers
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"deleted": True}
        assert container.store.get_document(body["id"]) is None


def test_deleted_during_parsing_not_resurrected(tmp_path) -> None:
    loader = GateLoader()
    loader.gate.set()  # 首次 ingest 不阻塞
    store, service = _direct_service(tmp_path, loader)
    try:
        path = tmp_path / "重提.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.ingest(str(path), corpus_id="research")

        loader.started.clear()
        loader.gate.clear()
        service.prepare(str(path), corpus_id="research")

        errors: list[BaseException] = []

        def _run() -> None:
            try:
                service.process(doc_id)
            except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        thread = threading.Thread(target=_run)
        thread.start()
        try:
            assert loader.started.wait(2.0), "重提解析未开始"
            # 绕过 API 守卫直接删除：行 + 切片都移除。
            store.delete_document(doc_id)
            service.indexer.delete_document(doc_id)
        finally:
            loader.gate.set()
        thread.join(5.0)
        assert not thread.is_alive()
        assert errors and isinstance(errors[0], IngestError)
        assert "已被删除" in str(errors[0])
        assert store.get_document(doc_id) is None
        assert store.count_chunks("research") == 0
    finally:
        loader.gate.set()
        store.close()


# ---------------------------------------------------------------------------
# 解析期间不覆盖旧行 / 恢复标题防御 / 失败保留旧产物
# ---------------------------------------------------------------------------
def test_parsing_does_not_overwrite_old_title_or_version(tmp_path) -> None:
    loader = GateLoader()
    loader.gate.set()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        first = _post_async(client, headers, path, title="旧标题").json()
        final = _wait_terminal(client, headers, runner, first["id"])
        assert final["title"] == "旧标题" and final["version"] == 1

        loader.started.clear()
        loader.gate.clear()
        second = _post_async(client, headers, path, title="新标题").json()
        assert second["id"] == first["id"]
        assert second["deduplicated"] is False
        assert loader.started.wait(2.0), "重提解析未开始"

        # 解析阻塞期间：行仍是 prepare 时的旧业务字段，解析结果尚未写回。
        mid = _status(client, headers, first["id"])
        assert mid["parse_status"] == "parsing"
        assert mid["title"] == "旧标题"
        assert mid["version"] == 1

        loader.gate.set()
        done = _wait_terminal(client, headers, runner, first["id"])
        assert done["parse_status"] == "indexed"
        assert done["title"] == "新标题"
        assert done["version"] == 2


def test_recover_restores_base_title_defensively(tmp_path) -> None:
    store, service = _direct_service(tmp_path, FastLoader())
    runner = IngestRunner(service)
    try:
        path = tmp_path / "标题恢复.txt"
        path.write_text(_TEXT, encoding="utf-8")
        doc_id = service.ingest(str(path), corpus_id="research", title="基准标题")
        base = store.get_document(doc_id)
        assert base is not None and base.version == 1
        chunk_count = store.count_chunks("research")

        service.prepare(str(path), corpus_id="research", title="新标题")
        # 模拟旧版本在解析期间已把「解析标题」写回中间行。
        doc = store.get_document(doc_id)
        assert doc is not None
        doc.title = "解析标题"
        doc.meta["_ingest"]["title_mode"] = "auto"
        store.save_document(doc)
        store.update_parse_status(doc_id, ParseStatus.PARSING)

        assert runner.recover() == []
        doc = store.get_document(doc_id)
        assert doc is not None
        assert doc.parse_status is ParseStatus.INDEXED
        assert doc.version == 1
        assert doc.title == "基准标题"
        assert doc.meta["_ingest"]["title_mode"] == "explicit"
        assert doc.meta["error_type"] == "IngestInterrupted"
        assert store.count_chunks("research") == chunk_count
    finally:
        runner.shutdown()
        store.close()


def test_failed_resubmit_keeps_old_parse_artifacts(tmp_path) -> None:
    loader = ToggleLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        first = _post_async(client, headers, path).json()
        final = _wait_terminal(client, headers, runner, first["id"])
        assert final["parse_status"] == "indexed"

        doc = container.store.get_document(first["id"])
        assert doc is not None
        old_text = doc.meta.get("text")
        old_blocks = doc.meta.get("blocks")
        assert old_text and old_blocks

        loader.fail = True
        _post_async(client, headers, path)
        failed = _wait_terminal(client, headers, runner, first["id"])
        assert failed["parse_status"] == "indexed"
        assert failed["error_type"] == "RuntimeError"

        doc = container.store.get_document(first["id"])
        assert doc is not None
        # 失败回滚后旧解析产物仍在（可直接查询历史正文）。
        assert doc.meta.get("text") == old_text
        assert doc.meta.get("blocks") == old_blocks
        # 旧产物与错误信息不得喂给 Loader。
        assert loader.last_meta is not None
        for key in ("text", "blocks", "error", "error_type"):
            assert key not in loader.last_meta


def test_resubmit_clears_stale_skipped_toc_lines(tmp_path) -> None:
    """DOCX 仅在新解析跳过 TOC 行数 >0 时写该 meta：重提无 TOC 须清旧值。"""
    loader = TocMetaLoader()
    loader.skip_toc = 3
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "规则.txt"
        path.write_text(_TEXT, encoding="utf-8")
        first = _post_async(client, headers, path).json()
        assert _wait_terminal(client, headers, runner, first["id"])[
            "parse_status"
        ] == "indexed"
        doc = container.store.get_document(first["id"])
        assert doc is not None and doc.meta["skipped_toc_lines"] == 3

        # 新解析无 TOC：旧计数不得经 loader_meta 残留到新版本。
        loader.skip_toc = 0
        _post_async(client, headers, path)
        done = _wait_terminal(client, headers, runner, first["id"])
        assert done["parse_status"] == "indexed" and done["version"] == 2
        assert loader.last_meta is not None
        assert "skipped_toc_lines" not in loader.last_meta
        doc = container.store.get_document(first["id"])
        assert doc is not None and "skipped_toc_lines" not in doc.meta


# ---------------------------------------------------------------------------
# 同步超时 / 非法分级 / OpenAPI / 容器冷启动
# ---------------------------------------------------------------------------
def test_run_sync_timeout_leaves_background_job_running(tmp_path) -> None:
    loader = GateLoader()
    store, service = _direct_service(tmp_path, loader)
    runner = IngestRunner(service)
    try:
        path = tmp_path / "超时.txt"
        path.write_text(_TEXT, encoding="utf-8")
        with pytest.raises(IngestError, match="超时"):
            runner.run_sync(str(path), corpus_id="research", timeout=0.2)
        docs = store.list_documents(corpus_id="research")
        assert len(docs) == 1
        doc_id = docs[0].id
        assert docs[0].parse_status in {ParseStatus.PENDING, ParseStatus.PARSING}

        loader.gate.set()
        assert runner.wait(doc_id, 5.0)
        doc = store.get_document(doc_id)
        assert doc is not None
        assert doc.parse_status is ParseStatus.INDEXED
        assert doc.version == 1
        assert store.count_chunks("research") > 0
    finally:
        loader.gate.set()
        runner.shutdown()
        store.close()


def test_async_invalid_data_level_returns_400_without_row(tmp_path) -> None:
    with _api(tmp_path, FastLoader()) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        response = client.post(
            "/api/v1/documents/async",
            json={
                "source_uri": str(path),
                "corpus_id": "research",
                "data_level": "top-secret",
            },
            headers=headers,
        )
        assert response.status_code == 400, response.text
        body = response.json()
        assert body["code"] == "ValidationError"
        assert "top-secret" in body["message"]
        assert "sensitive" in body["message"]
        assert container.store.count_documents() == 0


def test_openapi_documents_async_location_header() -> None:
    schema = create_app().openapi()
    location = schema["paths"]["/api/v1/documents/async"]["post"]["responses"][
        "202"
    ]["headers"]["Location"]
    assert location["description"] == "文档状态轮询路径"
    assert location["schema"]["type"] == "string"


def test_get_container_builds_and_recovers_once(monkeypatch) -> None:
    import finrag_saturn.api.deps as deps

    build_calls: list[int] = []
    recover_calls: list[int] = []

    class FakeRunner:
        def recover(self) -> None:
            recover_calls.append(1)

    class FakeContainer:
        def __init__(self) -> None:
            self.ingest_runner = FakeRunner()

    def fake_build_container():
        time.sleep(0.05)  # 放大冷启动竞争窗口
        build_calls.append(1)
        return FakeContainer()

    monkeypatch.setattr(deps, "build_container", fake_build_container)
    monkeypatch.setattr(deps, "_container", None)
    try:
        results: list[FakeContainer] = []

        def _call() -> None:
            results.append(deps.get_container())

        threads = [threading.Thread(target=_call) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5.0)
        assert len(build_calls) == 1
        assert len(recover_calls) == 1
        assert len(results) == 8 and all(item is results[0] for item in results)
    finally:
        deps._container = None


def test_recover_requeues_pending_and_fails_interrupted(tmp_path) -> None:
    store, service = _direct_service(tmp_path, FastLoader())
    runner = IngestRunner(service)
    try:
        path = tmp_path / "恢复.txt"
        path.write_text(_TEXT, encoding="utf-8")
        pending_id = service.prepare(str(path), corpus_id="research")

        store.save_document(
            Document(
                id="parsing-doc",
                corpus_id="research",
                title="解析中",
                source_uri=str(tmp_path / "parsing.txt"),
                format="txt",
                parse_status=ParseStatus.PARSING,
            )
        )
        store.save_document(
            Document(
                id="indexing-doc",
                corpus_id="research",
                title="索引中",
                source_uri=str(tmp_path / "indexing.txt"),
                format="txt",
                parse_status=ParseStatus.INDEXING,
            )
        )

        resumed = runner.recover()
        assert pending_id in resumed
        assert runner.wait(pending_id, 5.0)
        assert store.get_document(pending_id).parse_status is ParseStatus.INDEXED

        for document_id in ("parsing-doc", "indexing-doc"):
            doc = store.get_document(document_id)
            assert doc is not None and doc.parse_status is ParseStatus.FAILED
            assert doc.meta["error"] == "服务重启中断"
            assert doc.meta["error_type"] == "IngestInterrupted"
    finally:
        runner.shutdown()
        store.close()


def test_recover_logs_missing_document_as_info_not_failed(
    tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    """恢复扫描后行被删除（missing）不得计入「已置 failed」，仅 info 级提示。"""
    store, service = _direct_service(tmp_path, FastLoader())
    runner = IngestRunner(service)
    try:
        store.save_document(
            Document(
                id="vanished-doc",
                corpus_id="research",
                title="已消失",
                source_uri=str(tmp_path / "vanished.txt"),
                format="txt",
                parse_status=ParseStatus.PARSING,
            )
        )
        original = store.list_documents

        def _list_then_delete(*, corpus_id=None):
            docs = original(corpus_id=corpus_id)
            store._execute("DELETE FROM documents WHERE id = 'vanished-doc'")
            return docs

        store.list_documents = _list_then_delete  # type: ignore[method-assign]
        with caplog.at_level(
            logging.INFO, logger="finrag_saturn.services.ingest_runner"
        ):
            assert runner.recover() == []
        assert "恢复时已不存在" in caplog.text
        assert "已置 failed" not in caplog.text
        assert store.get_document("vanished-doc") is None
    finally:
        runner.shutdown()
        store.close()


# ---------------------------------------------------------------------------
# 切片 anchor 契约与跨文档隔离（T-INT-06 / T-CHK-09）
# ---------------------------------------------------------------------------
def _chunks_of(container, document_id: str):
    return [
        chunk
        for chunk, _, _ in container.store.load_chunks()
        if chunk.doc_id == document_id
    ]


def test_async_chunks_carry_anchor_contract(tmp_path) -> None:
    loader = FastLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")

        body = _post_async(client, headers, path).json()
        final = _wait_terminal(client, headers, runner, body["id"])
        assert final["parse_status"] == "indexed"

        chunks = _chunks_of(container, body["id"])
        assert chunks
        for chunk in chunks:
            anchor = chunk.anchor
            assert anchor["strategy_version"] == 2
            assert anchor["block_index"] == 0
            assert len(anchor.get("warnings", [])) <= 3
            assert anchor["char_exact"] is True
            source = _TEXT
            assert (
                source[anchor["char_start"] : anchor["char_end"]].strip()
                == chunk.text
            )


def test_async_running_state_not_shared_between_documents(tmp_path) -> None:
    loader = FastLoader()
    with _api(tmp_path, loader) as (client, container, runner, headers):
        first_path = tmp_path / "法规A.txt"
        first_path.write_text(
            "第一章 总则\n第一条 正文内容。\n第三章 业务规则",
            encoding="utf-8",
        )
        second_path = tmp_path / "事项B.txt"
        second_path.write_text("本文件仅描述风险事项。", encoding="utf-8")

        first = _post_async(client, headers, first_path).json()
        assert _wait_terminal(client, headers, runner, first["id"])[
            "parse_status"
        ] == "indexed"
        second = _post_async(client, headers, second_path).json()
        assert _wait_terminal(client, headers, runner, second["id"])[
            "parse_status"
        ] == "indexed"

        chunks_b = _chunks_of(container, second["id"])
        assert chunks_b
        assert all(
            chunk.anchor.get("section_path", []) == [] for chunk in chunks_b
        )
