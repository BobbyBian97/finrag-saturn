"""T2c 单元测试（默认轮可跑，不依赖任何基础设施）。

覆盖：
- 配置校验：queue_backend=arq 的组合约束（postgres 事实源 / Valkey URL /
  队列名 / 超时）与 FINRAG_RERANK_BASE_URL 校验；
- ArqIngestRunner：fake arq pool 下的 enqueue 先去重（命中在飞不 prepare、
  不投递；真实 prepare 的 attempt 快照不被重试扰动）/ 终态重提投递新作业、
  run_sync 轮询（成功/失败/超时）、recover 三态、fail-closed；
- worker 作业函数：to_thread 执行 + 单文档异常隔离 + WorkerSettings 关键参数；
- prepare 并发收敛：SQLite 无新约束、行为不变（同 id、单行）。

真实 Valkey/PG 端到端见 test_t2c_arq.py（gated）；PG 唯一索引与并发 prepare
见 test_t2c_pg.py（gated）。
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path

import pytest

from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import IngestError, ProviderError, ValidationError
from finrag_saturn.services.arq_ingest_runner import (
    ArqIngestRunner,
    job_id_for,
    redis_settings_from,
)
from finrag_saturn.services.ingest_service import _is_active_source_conflict
from finrag_saturn.types import DataLevel, Document, ParseStatus


def _arq_settings(**overrides) -> Settings:
    base = dict(
        env="dev",
        db_path="data/unused.db",
        queue_backend="arq",
        store_backend="postgres",
        pg_dsn="postgresql://finrag@127.0.0.1:5432/finrag_t2a",
        valkey_url="redis://127.0.0.1:6379/9",
        ingest_queue="finrag:ingest:test",
        api_key="test",
    )
    base.update(overrides)
    return Settings(**base)


# ---------------------------------------------------------------------------
# 配置校验
# ---------------------------------------------------------------------------
def test_queue_backend_rejects_sqlite_store() -> None:
    with pytest.raises(ValueError, match="需要 FINRAG_STORE_BACKEND=postgres"):
        Settings(queue_backend="arq", store_backend="sqlite")


def test_queue_backend_rejects_unknown_value() -> None:
    with pytest.raises(ValueError, match="仅支持 local\\|arq"):
        Settings(queue_backend="beanstalk")


def test_queue_backend_rejects_invalid_valkey_url() -> None:
    with pytest.raises(ValueError, match="FINRAG_VALKEY_URL 必须是 redis"):
        _arq_settings(valkey_url="valkey://127.0.0.1:6379/0")


def test_queue_backend_rejects_inline_valkey_credentials() -> None:
    for url in (
        "redis://user:pass@127.0.0.1:6379/0",
        "redis://:secret@127.0.0.1:6379/0",
    ):
        with pytest.raises(ValueError, match="不得包含用户名或口令"):
            _arq_settings(valkey_url=url)


def test_queue_backend_rejects_blank_queue_and_bad_timeout() -> None:
    with pytest.raises(ValueError, match="FINRAG_INGEST_QUEUE 不得为空"):
        _arq_settings(ingest_queue="")
    with pytest.raises(ValueError, match="INGEST_JOB_TIMEOUT 必须为正数"):
        _arq_settings(ingest_job_timeout=0)


def test_queue_backend_accepts_postgres_arq() -> None:
    settings = _arq_settings()
    assert settings.queue_backend == "arq"
    assert settings.valkey_password == ""  # repr=False，可空


def test_queue_backend_local_keeps_defaults_untouched() -> None:
    """local 默认不触发 arq 校验：空 URL/队列配置不报错（行为逐字节不变）。"""
    settings = Settings(db_path="data/x.db")
    assert settings.queue_backend == "local"
    assert settings.valkey_url == "redis://127.0.0.1:6379/0"
    assert settings.ingest_queue == "finrag:ingest"


def test_rerank_base_url_validation() -> None:
    with pytest.raises(ValueError, match="FINRAG_RERANK_BASE_URL 必须是 http"):
        Settings(rerank_base_url="redis://127.0.0.1:8001")
    with pytest.raises(ValueError, match="FINRAG_RERANK_BASE_URL 不得包含"):
        Settings(rerank_base_url="http://user:pass@127.0.0.1:8001/v1")
    assert Settings(rerank_base_url="").rerank_base_url == ""  # 默认回退 base_url
    ok = Settings(rerank_base_url="http://127.0.0.1:8001/v1")
    assert ok.rerank_base_url == "http://127.0.0.1:8001/v1"


def test_redis_settings_from_settings_maps_url_and_password() -> None:
    pytest.importorskip("arq")
    settings = _arq_settings(valkey_url="rediss://127.0.0.1:6380/3")
    redis = redis_settings_from(settings)
    assert (redis.host, redis.port, redis.database, redis.ssl) == ("127.0.0.1", 6380, 3, True)
    assert redis.password is None  # 口令为空 → None，绝不内联 URL

    secret = _arq_settings(valkey_password="s3cret")
    assert redis_settings_from(secret).password == "s3cret"


# ---------------------------------------------------------------------------
# 冲突识别（PG 部分唯一索引的收敛入口）
# ---------------------------------------------------------------------------
class _Diag:
    def __init__(self, name: str) -> None:
        self.constraint_name = name


class _PsqlCause(Exception):
    """模拟 psycopg 唯一约束冲突（__cause__ 必须是 BaseException）。"""

    def __init__(self, name: str) -> None:
        super().__init__("duplicate key")
        self.diag = _Diag(name)


def test_active_source_conflict_detection() -> None:
    wrapped = ProviderError("PG 操作失败")
    wrapped.__cause__ = _PsqlCause("uq_documents_active_source")
    assert _is_active_source_conflict(wrapped) is True

    # 其他约束名 / 无 diag / 裸异常：一律不命中（原样抛出，SQLite 行为不变）。
    other = ProviderError("PG 操作失败")
    other.__cause__ = _PsqlCause("documents_pkey")
    assert _is_active_source_conflict(other) is False
    assert _is_active_source_conflict(ProviderError("x")) is False
    assert _is_active_source_conflict(Exception("x")) is False


# ---------------------------------------------------------------------------
# ArqIngestRunner（fake arq pool；不连接任何真实服务）
# ---------------------------------------------------------------------------
class _FakeJob:
    def __init__(self, job_id: str) -> None:
        self.job_id = job_id


class FakePool:
    """模拟 arq ArqRedis.enqueue_job 的在飞去重（job key 生命周期）。"""

    def __init__(self) -> None:
        self.active: set[str] = set()
        self.calls: list[str | None] = []

    async def enqueue_job(self, function, *args, _job_id=None, _queue_name=None, **kwargs):
        self.calls.append(_job_id)
        if _job_id in self.active:
            return None
        self.active.add(_job_id)
        return _FakeJob(_job_id)

    async def aclose(self) -> None:
        return None


class FakeStore:
    """runner 只读 get_document / list_documents / find_document_by_source。"""

    def __init__(self) -> None:
        self.docs: dict[str, Document] = {}

    def get_document(self, document_id: str) -> Document | None:
        return self.docs.get(document_id)

    def find_document_by_source(
        self, corpus_id: str, source_uri: str
    ) -> Document | None:
        for doc in self.docs.values():
            if doc.corpus_id == corpus_id and doc.source_uri == source_uri:
                return doc
        return None

    def list_documents(self, *, corpus_id: str | None = None) -> list[Document]:
        return list(self.docs.values())


class FakeIngest:
    """模拟 prepare / raise_if_failed / resolve_interrupted（同源同 id 语义）。"""

    def __init__(self, store: FakeStore) -> None:
        self.store = store
        self._ids: dict[tuple[str, str], str] = {}
        self._prepare_lock = threading.Lock()
        self.prepare_calls = 0
        self.interrupt_outcomes: dict[str, str] = {}
        self.resolved: list[str] = []
        self.failures: dict[str, tuple[str, str | None]] = {}

    def prepare(self, source=None, *, file_id=None, corpus_id, title=None,
                data_level=DataLevel.INTERNAL, created_by="", effective_date=None,
                expiry_date=None, meta=None) -> str:
        # 锁内 check+create：模拟 PG 在飞同源唯一索引的并发收敛（多线程
        # find→prepare 竞态下仍收敛为同一 document_id）。
        with self._prepare_lock:
            self.prepare_calls += 1
            source_uri = f"upload://{file_id}" if file_id else str(source)
            key = (corpus_id, source_uri)
            document_id = self._ids.get(key)
            if document_id is None:
                document_id = f"doc-{len(self._ids) + 1}"
                self._ids[key] = document_id
                self.store.docs[document_id] = Document(
                    id=document_id,
                    corpus_id=corpus_id,
                    title=title or source_uri,
                    source_uri=source_uri,
                    format="txt",
                    parse_status=ParseStatus.PENDING,
                )
            else:
                # 重提：仅置 PENDING（最小模拟真实 prepare 的状态迁移）；
                # 行可能已被旁路删除（run_sync 用例），绝不复活。
                row = self.store.docs.get(document_id)
                if row is not None:
                    row.parse_status = ParseStatus.PENDING
            return document_id

    def raise_if_failed(self, document_id: str) -> None:
        failure = self.failures.get(document_id)
        if failure is None:
            return
        error, error_type = failure
        if error_type == "IngestError":
            raise IngestError(error)
        raise IngestError(f"文档接入失败：{error}")

    def resolve_interrupted(self, document_id: str, *, reason: str = "服务重启中断") -> str:
        self.resolved.append(document_id)
        return self.interrupt_outcomes.get(document_id, "restored")


def _runner(store: FakeStore, ingest: FakeIngest) -> tuple[ArqIngestRunner, FakePool]:
    runner = ArqIngestRunner(ingest, settings=_arq_settings(), store=store)  # type: ignore[arg-type]
    pool = FakePool()
    runner._pool = pool  # 预置 fake pool：绕过懒创建，不触达真实 Valkey
    # 默认视作无活跃作业（FakePool 不实现 arq Job.status）；需要验证在飞
    # 跳过的用例单独覆盖。
    runner._job_is_active = lambda _document_id: False  # type: ignore[method-assign]
    return runner, pool


def _wait_row(store: FakeStore, document_id: str, timeout: float = 5.0) -> Document:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        doc = store.docs.get(document_id)
        if doc is not None:
            return doc
        time.sleep(0.01)
    raise AssertionError("PENDING 行未在限期内落库")


def test_enqueue_first_submission_dispatches_job() -> None:
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, pool = _runner(store, ingest)
    try:
        document_id, deduplicated = runner.enqueue(
            "C:/data/三季报.txt", corpus_id="research"
        )
        assert (document_id, deduplicated) == ("doc-1", False)
        assert pool.calls == [job_id_for("doc-1")]
        assert job_id_for("doc-1") == "ingest:doc-1"
        assert store.docs["doc-1"].parse_status is ParseStatus.PENDING
    finally:
        runner.shutdown()


def test_enqueue_inflight_duplicate_is_deduplicated() -> None:
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, pool = _runner(store, ingest)
    try:
        first = runner.enqueue("C:/data/三季报.txt", corpus_id="research")
        second = runner.enqueue("C:/data/三季报.txt", corpus_id="research")
        assert first == ("doc-1", False)
        # 先去重语义（与本地「命中在飞直接返回」逐字对齐）：第二次在 store
        # 层命中在飞 → 同一 id、deduplicated=True，不 prepare、不二次投递。
        assert second == ("doc-1", True)
        assert ingest.prepare_calls == 1
        assert pool.calls == [job_id_for("doc-1")]
        # 并发多线程提交（find→prepare 竞态窗口）：同样只产生一个在飞作业。
        results: list[tuple[str, bool]] = []
        barrier = threading.Barrier(4)

        def _submit() -> None:
            barrier.wait()
            results.append(runner.enqueue("C:/data/年报.txt", corpus_id="research"))

        threads = [threading.Thread(target=_submit) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5.0)
        ids = {doc_id for doc_id, _ in results}
        assert ids == {"doc-2"}
        assert [deduplicated for _, deduplicated in results].count(False) == 1
    finally:
        runner.shutdown()


def test_enqueue_without_source_or_file_id_raises_validation_error() -> None:
    """source/file_id 二者都缺：去重键推导即抛与本地同文案的 ValidationError。"""
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, _ = _runner(store, ingest)
    try:
        with pytest.raises(ValidationError, match="必须提供服务器路径 source"):
            runner.enqueue(None, corpus_id="research")
        assert ingest.prepare_calls == 0  # 未触达 prepare / 存储
    finally:
        runner.shutdown()


def test_resubmit_after_terminal_creates_new_job() -> None:
    """keep_result=0 语义：作业完成且行终态后，重提投递新作业（版本 +1）。"""
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, pool = _runner(store, ingest)
    try:
        first = runner.enqueue("C:/data/三季报.txt", corpus_id="research")
        assert first[1] is False
        # 模拟 worker 完成：job key 删除、不写 result key、行进入终态。
        pool.active.discard(job_id_for("doc-1"))
        store.docs["doc-1"].parse_status = ParseStatus.INDEXED
        # 终态后重提：不命中在飞 → prepare 复用同一行（行回 PENDING）并投递
        # 新作业。
        second = runner.enqueue("C:/data/三季报.txt", corpus_id="research")
        assert second == ("doc-1", False)
        assert ingest.prepare_calls == 2
        assert pool.calls.count(job_id_for("doc-1")) == 2
        assert store.docs["doc-1"].parse_status is ParseStatus.PENDING
    finally:
        runner.shutdown()


# ---------------------------------------------------------------------------
# enqueue 先去重（真实 prepare / attempt 快照；SQLite 默认轮可跑）
# ---------------------------------------------------------------------------
_T2C_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
)


def _full_service(tmp_path: Path):
    """TextLoader + HybridIndex：可真实走完 ingest → INDEXED（版本 1）。"""
    from finrag_saturn.adapters.parsers.text import TextLoader
    from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
    from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
    from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
    from finrag_saturn.core.ingest.loaders import LoaderRegistry
    from finrag_saturn.services.ingest_service import IngestService
    from finrag_saturn.types import ChunkPolicy

    store = SqliteStore(str(tmp_path / "finrag.db"))
    registry = LoaderRegistry()
    registry.register(TextLoader())
    chunker = FixedWindowChunker(ChunkPolicy(size=200, overlap=40, min_chunk_chars=0))
    service = IngestService(
        loaders=registry,
        chunker=chunker,
        indexer=HybridIndex(store=store),
        store=store,
        audit_logger=store,
    )
    return store, service


def _inflight_after_resubmit(tmp_path: Path):
    """共同前置：完整接入至 INDEXED → 终态后经 runner 重提。

    重提后行回 PENDING、``meta["_ingest"]["attempt"]`` 基准 = 上一成功版本
    （base_status=indexed）、恰好一个作业在飞。此阶段本身即「终态重提仍走
    prepare + 投递新作业」的回归（下方三条用例分别固化其契约）。
    """
    store, service = _full_service(tmp_path)
    path = tmp_path / "三季报.txt"
    path.write_text(_T2C_TEXT, encoding="utf-8")
    document_id = service.ingest(str(path), corpus_id="research")
    runner = ArqIngestRunner(service, settings=_arq_settings(), store=store)  # type: ignore[arg-type]
    pool = FakePool()
    runner._pool = pool  # 预置 fake pool：不触达真实 Valkey
    resubmit_id, deduplicated = runner.enqueue(str(path), corpus_id="research")
    assert (resubmit_id, deduplicated) == (document_id, False)
    row = store.get_document(document_id)
    assert row is not None
    assert row.parse_status is ParseStatus.PENDING
    assert row.meta["_ingest"]["attempt"]["base_status"] == "indexed"
    assert pool.calls == [job_id_for(document_id)]
    return store, service, runner, pool, document_id, path


def test_resubmit_after_indexed_prepares_and_dispatches_new_job(tmp_path) -> None:
    """终态（INDEXED）重提：仍走 prepare + 投递新作业，attempt 基准正确。"""
    store, _service, runner, pool, document_id, _path = _inflight_after_resubmit(
        tmp_path
    )
    try:
        row = store.get_document(document_id)
        assert row is not None
        assert row.parse_status is ParseStatus.PENDING  # prepare 已重置
        attempt = row.meta["_ingest"]["attempt"]
        assert attempt["base_status"] == "indexed"  # 基准 = 上一成功版本
        assert attempt["base_version"] == 1
        assert pool.calls == [job_id_for(document_id)]  # 投递了新作业
    finally:
        runner.shutdown()
        store.close()


def test_inflight_pending_duplicate_keeps_attempt_snapshot(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在飞（PENDING）重复提交：不 prepare、attempt 快照原样。

    修复前的偏差：第二次 prepare 会把行重置 PENDING 并覆盖 attempt
    （base_status 由 indexed 变 pending）；中断恢复的基准随之丢失。
    """
    store, service, runner, pool, document_id, path = _inflight_after_resubmit(
        tmp_path
    )
    try:
        before = store.get_document(document_id)
        assert before is not None
        attempt_before = dict(before.meta["_ingest"]["attempt"])
        prepare_calls: list[dict] = []
        original_prepare = service.prepare

        def _spy(*args, **kwargs) -> str:
            prepare_calls.append(dict(kwargs))
            return original_prepare(*args, **kwargs)

        monkeypatch.setattr(service, "prepare", _spy)
        # 重复提交（携带不同载荷也不得扰动在飞行）。
        duplicate_id, deduplicated = runner.enqueue(
            str(path),
            corpus_id="research",
            title="重复提交试图改标题",
            meta={"note": "重试载荷"},
        )
        assert (duplicate_id, deduplicated) == (document_id, True)
        assert prepare_calls == []  # prepare 不再被调用
        after = store.get_document(document_id)
        assert after is not None
        assert after.parse_status is ParseStatus.PENDING
        assert after.meta["_ingest"]["attempt"] == attempt_before  # 快照逐键一致
        assert after.title == before.title  # 业务字段不被重试载荷覆盖
        assert pool.calls == [job_id_for(document_id)]  # 不产生第二个作业
    finally:
        runner.shutdown()
        store.close()


def test_inflight_parsing_duplicate_keeps_status(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在飞（PARSING）重复提交：状态不被打回 PENDING、不 prepare、不投递。"""
    store, service, runner, pool, document_id, path = _inflight_after_resubmit(
        tmp_path
    )
    try:
        store.update_parse_status(document_id, ParseStatus.PARSING)
        prepare_calls: list[dict] = []
        original_prepare = service.prepare

        def _spy(*args, **kwargs) -> str:
            prepare_calls.append(dict(kwargs))
            return original_prepare(*args, **kwargs)

        monkeypatch.setattr(service, "prepare", _spy)
        duplicate_id, deduplicated = runner.enqueue(str(path), corpus_id="research")
        assert (duplicate_id, deduplicated) == (document_id, True)
        assert prepare_calls == []
        row = store.get_document(document_id)
        assert row is not None
        assert row.parse_status is ParseStatus.PARSING  # 不被打回 PENDING
        assert pool.calls == [job_id_for(document_id)]  # 不投递
    finally:
        runner.shutdown()
        store.close()


def test_enqueue_fail_closed_when_valkey_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valkey 不可达 → ProviderError（绝不静默回退进程内解析）。"""
    pytest.importorskip("arq")

    async def _boom(*args, **kwargs):
        raise ConnectionError("valkey down")

    monkeypatch.setattr("arq.connections.create_pool", _boom)
    store = FakeStore()
    ingest = FakeIngest(store)
    runner = ArqIngestRunner(ingest, settings=_arq_settings(), store=store)  # type: ignore[arg-type]
    try:
        with pytest.raises(ProviderError, match="作业投递失败"):
            runner.enqueue("C:/data/三季报.txt", corpus_id="research")
        # prepare 已落 PENDING 行（失败后由 recover 重投，不静默丢弃）。
        assert store.docs["doc-1"].parse_status is ParseStatus.PENDING
    finally:
        runner.shutdown()


def test_run_sync_polls_store_until_terminal() -> None:
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, pool = _runner(store, ingest)
    try:
        # 模拟独立 worker 进程：投递后在另一线程把行推进到 INDEXED。
        def _worker() -> None:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if pool.calls:
                    doc = store.docs.get("doc-1")
                    if doc is not None and doc.parse_status is ParseStatus.PENDING:
                        time.sleep(0.1)
                        doc.parse_status = ParseStatus.INDEXED
                        doc.version = 1
                        return
                time.sleep(0.02)

        thread = threading.Thread(target=_worker)
        thread.start()
        try:
            document_id = runner.run_sync(
                "C:/data/三季报.txt", corpus_id="research", timeout=5.0
            )
        finally:
            thread.join(5.0)
        assert document_id == "doc-1"
    finally:
        runner.shutdown()


def test_run_sync_timeout_raises_ingest_error() -> None:
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, _ = _runner(store, ingest)
    try:
        with pytest.raises(IngestError, match="超时"):
            runner.run_sync("C:/data/慢文件.txt", corpus_id="research", timeout=0.3)
        doc = store.docs["doc-1"]
        assert doc.parse_status is ParseStatus.PENDING  # 行仍在，可轮询
    finally:
        runner.shutdown()


def test_run_sync_failure_raises_ingest_error() -> None:
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, _ = _runner(store, ingest)
    try:
        ingest.failures["doc-1"] = ("模拟解析失败", "RuntimeError")

        def _fail() -> None:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                doc = store.docs.get("doc-1")
                if doc is not None:
                    time.sleep(0.05)
                    doc.parse_status = ParseStatus.FAILED
                    return
                time.sleep(0.02)

        thread = threading.Thread(target=_fail)
        thread.start()
        try:
            with pytest.raises(IngestError, match="文档接入失败：模拟解析失败"):
                runner.run_sync("C:/data/坏文件.txt", corpus_id="research", timeout=5.0)
        finally:
            thread.join(5.0)
    finally:
        runner.shutdown()


def test_run_sync_missing_document_raises_ingest_error() -> None:
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, _ = _runner(store, ingest)
    try:
        ingest.prepare("C:/data/三季报.txt", corpus_id="research")
        store.docs.clear()  # 在飞期间被旁路删除
        with pytest.raises(IngestError, match="文档已不存在"):
            runner.run_sync("C:/data/三季报.txt", corpus_id="research", timeout=1.0)
    finally:
        runner.shutdown()


def test_recover_requeues_pending_and_resolves_interrupted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, pool = _runner(store, ingest)
    try:
        pending_id = ingest.prepare("C:/data/恢复.txt", corpus_id="research")
        parsing = Document(
            id="parsing-doc", corpus_id="research", title="解析中",
            source_uri="s/parsing.txt", format="txt", parse_status=ParseStatus.PARSING,
        )
        indexing = Document(
            id="indexing-doc", corpus_id="research", title="索引中",
            source_uri="s/indexing.txt", format="txt", parse_status=ParseStatus.INDEXING,
        )
        store.docs["parsing-doc"] = parsing
        store.docs["indexing-doc"] = indexing
        ingest.interrupt_outcomes["parsing-doc"] = "restored"
        ingest.interrupt_outcomes["indexing-doc"] = "failed"

        with caplog.at_level(
            logging.INFO, logger="finrag_saturn.services.arq_ingest_runner"
        ):
            resumed = runner.recover()
        assert resumed == [pending_id]
        assert pool.calls == [job_id_for(pending_id)]
        assert ingest.resolved == ["parsing-doc", "indexing-doc"]
        # 统计口径与 IngestRunner 一致：restored/interrupted 计 warning、
        # resumed 计 info。
        assert "已恢复上一成功版本" in caplog.text
        assert "中断文档已置 failed" in caplog.text
        assert "重新入队 1 个 pending 文档" in caplog.text
    finally:
        runner.shutdown()


def test_recover_skips_document_with_live_job() -> None:
    """API 重启时 worker 仍在执行：不得把在飞作业判为中断并删其切片。"""
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, _ = _runner(store, ingest)
    try:
        store.docs["live-doc"] = Document(
            id="live-doc",
            corpus_id="research",
            title="解析中",
            source_uri="s/live.txt",
            format="txt",
            parse_status=ParseStatus.PARSING,
        )
        runner._job_is_active = lambda document_id: document_id == "live-doc"  # type: ignore[method-assign]
        assert runner.recover() == []
        assert ingest.resolved == []
    finally:
        runner.shutdown()


def test_recover_skips_rows_that_became_terminal() -> None:
    """worker 在列表快照后完成：重读终态行不得再判为中断。"""
    store = FakeStore()
    stale = Document(
        id="finished-doc",
        corpus_id="research",
        title="已完成",
        source_uri="s/finished.txt",
        format="txt",
        parse_status=ParseStatus.PARSING,
    )
    finished = Document(
        id="finished-doc",
        corpus_id="research",
        title="已完成",
        source_uri="s/finished.txt",
        format="txt",
        parse_status=ParseStatus.INDEXED,
        version=2,
    )
    store.docs[finished.id] = finished

    class _StaleListingStore(FakeStore):
        def list_documents(self, *, corpus_id: str | None = None):
            return [stale]

    store = _StaleListingStore()
    store.docs[finished.id] = finished
    ingest = FakeIngest(store)
    runner, _ = _runner(store, ingest)
    try:
        assert runner.recover() == []
        assert ingest.resolved == []
        assert store.docs[finished.id].parse_status is ParseStatus.INDEXED
    finally:
        runner.shutdown()


def test_recover_survives_valkey_failure_for_pending(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Valkey 不可达时 recover 只记录并跳过，绝不阻断 API 启动。"""
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, _ = _runner(store, ingest)
    try:
        pending_id = ingest.prepare("C:/data/待恢复.txt", corpus_id="research")

        def _boom(document_id: str):
            raise ProviderError(f"Valkey 不可达：{document_id}")

        runner._submit = _boom  # type: ignore[method-assign]
        with caplog.at_level(
            logging.WARNING, logger="finrag_saturn.services.arq_ingest_runner"
        ):
            assert runner.recover() == []
        assert pending_id == "doc-1"
        assert store.docs[pending_id].parse_status is ParseStatus.PENDING
        assert "Valkey 不可达" in caplog.text
    finally:
        runner.shutdown()


def test_recover_pending_already_queued_is_not_recounted() -> None:
    """job 已在队列（返回 None）时不计入 resumed，也不重复投递。"""
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, pool = _runner(store, ingest)
    try:
        pending_id = ingest.prepare("C:/data/已在队列.txt", corpus_id="research")
        pool.active.add(job_id_for(pending_id))  # 模拟作业仍在队列/执行中
        assert runner.recover() == []
        assert pool.calls == [job_id_for(pending_id)]  # 只投递过一次
    finally:
        runner.shutdown()


def test_recover_missing_document_logs_info_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, _ = _runner(store, ingest)
    try:
        ingest.interrupt_outcomes["ghost"] = "missing"
        store.docs["ghost"] = Document(
            id="ghost", corpus_id="research", title="已消失",
            source_uri="s/ghost.txt", format="txt", parse_status=ParseStatus.PARSING,
        )
        with caplog.at_level(
            logging.INFO, logger="finrag_saturn.services.arq_ingest_runner"
        ):
            assert runner.recover() == []
        assert "恢复时已不存在" in caplog.text
        assert "已置 failed" not in caplog.text
    finally:
        runner.shutdown()


def test_wait_polls_store_not_valkey() -> None:
    """wait 不依赖 Valkey：纯事实源轮询，超时 False、终态 True。"""
    store = FakeStore()
    ingest = FakeIngest(store)
    runner, _ = _runner(store, ingest)
    try:
        ingest.prepare("C:/data/三季报.txt", corpus_id="research")
        assert runner.wait("doc-1", 0.1) is False  # PENDING 未到终态
        store.docs["doc-1"].parse_status = ParseStatus.INDEXED
        assert runner.wait("doc-1", 1.0) is True
        assert runner.wait("missing-doc", 0.1) is True  # 行不存在按已终态处理
    finally:
        runner.shutdown()


# ---------------------------------------------------------------------------
# worker 作业函数与 WorkerSettings
# ---------------------------------------------------------------------------
def test_worker_job_runs_to_thread_and_isolates_exceptions() -> None:
    pytest.importorskip("arq")
    from finrag_saturn.worker import ingest_document

    threads: list[threading.Thread] = []
    documents: list[str] = []

    class RecordingIngest:
        def process(self, document_id: str) -> None:
            threads.append(threading.current_thread())
            documents.append(document_id)

    asyncio.run(ingest_document({"ingest": RecordingIngest()}, "doc-1"))
    assert documents == ["doc-1"]
    assert threads and threads[0] is not threading.main_thread()

    class ExplodingIngest:
        def process(self, document_id: str) -> None:
            raise RuntimeError("模拟解析失败")

    class IngestErrorIngest:
        def process(self, document_id: str) -> None:
            raise IngestError("模拟接入失败")

    # 单文档异常只记录，不得向上抛（对齐进程内 _worker 防御语义）。
    asyncio.run(ingest_document({"ingest": ExplodingIngest()}, "doc-2"))
    asyncio.run(ingest_document({"ingest": IngestErrorIngest()}, "doc-3"))


def test_worker_settings_shape() -> None:
    """keep_result=0（重提不被误挡）+ max_jobs=1 + 队列/超时来自 Settings。"""
    pytest.importorskip("arq")
    from finrag_saturn.worker import WorkerSettings

    assert WorkerSettings.keep_result == 0
    assert WorkerSettings.max_jobs == 1
    assert WorkerSettings.queue_name  # 来自 Settings.ingest_queue
    assert WorkerSettings.job_timeout > 0
    assert [fn.__name__ for fn in WorkerSettings.functions] == ["ingest_document"]


# ---------------------------------------------------------------------------
# prepare 并发收敛：SQLite 无新约束、行为不变
# ---------------------------------------------------------------------------
def _sqlite_service(tmp_path: Path):
    from finrag_saturn.adapters.parsers.text import TextLoader
    from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
    from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
    from finrag_saturn.core.ingest.loaders import LoaderRegistry
    from finrag_saturn.services.ingest_service import IngestService
    from finrag_saturn.types import ChunkPolicy

    store = SqliteStore(str(tmp_path / "finrag.db"))
    registry = LoaderRegistry()
    registry.register(TextLoader())
    service = IngestService(
        loaders=registry,
        chunker=FixedWindowChunker(ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)),
        indexer=None,  # type: ignore[arg-type] - prepare 不触达索引
        store=store,
    )
    return store, service


def test_sqlite_prepare_resubmit_keeps_identity(tmp_path) -> None:
    """SQLite 正常路径不变：重提同源返回同一 id、单行、置 PENDING。"""
    store, service = _sqlite_service(tmp_path)
    try:
        path = tmp_path / "年报.txt"
        document_id = service.prepare(str(path), corpus_id="research")
        assert service.prepare(str(path), corpus_id="research") == document_id
        docs = store.list_documents(corpus_id="research")
        assert len(docs) == 1
        assert docs[0].parse_status is ParseStatus.PENDING
        assert docs[0].id == document_id
    finally:
        store.close()


def test_prepare_unrelated_store_error_still_propagates(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """新 except 分支只吞唯一约束冲突：其他存储异常原样抛出（不吞成假成功）。"""
    store, service = _sqlite_service(tmp_path)
    try:
        def _boom(doc) -> None:
            raise RuntimeError("模拟存储故障")

        monkeypatch.setattr(store, "save_document", _boom)
        with pytest.raises(RuntimeError, match="模拟存储故障"):
            service.prepare(str(tmp_path / "坏库.txt"), corpus_id="research")
        assert store.count_documents("research") == 0
    finally:
        store.close()

