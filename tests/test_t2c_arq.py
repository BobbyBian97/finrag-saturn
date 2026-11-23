"""T2c arq 端到端集成测试（真实 Valkey + 演练库 PG finrag_t2a*）。

默认 skip：需同时设置三个环境变量才运行：
  FINRAG_TEST_VALKEY_URL      如 redis://127.0.0.1:6379/0
  FINRAG_TEST_VALKEY_PASSWORD  口令——只经环境变量传递，绝不进入
                              命令行文本/断言/日志/提交。
  FINRAG_TEST_PG_DSN          演练库 DSN——本文件强制库名以 finrag_t2a 开头。

资源隔离：独立作业队列名 ``finrag:ingest:test:{pid}_{rand}``；teardown 只删
本会话创建的队列键与 arq 作业键（arq:job/result/retry/in_progress:
ingest:{doc_id}），绝不 flush 整库、不触碰其他队列。

worker 与测试同进程 burst 模式（create_worker(WorkerSettings, burst=True)，
复用真实 ingest_document 作业函数与 worker 参数形态）；独立 worker 进程的
实测（python -m finrag_saturn.worker）见 T2c 交付报告。
"""
from __future__ import annotations

import os
import random
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest

pytest.importorskip("arq")
pytest.importorskip("psycopg_pool")
pytest.importorskip("alembic")

from finrag_saturn.adapters.stores.hybrid_index import HybridIndex  # noqa: E402
from finrag_saturn.adapters.stores.pg_store import PgStore  # noqa: E402
from finrag_saturn.config import Settings  # noqa: E402
from finrag_saturn.services.arq_ingest_runner import (  # noqa: E402
    ArqIngestRunner,
    job_id_for,
    redis_settings_from,
)
from finrag_saturn.services.ingest_service import IngestService  # noqa: E402

PG_DSN = os.environ.get("FINRAG_TEST_PG_DSN", "").strip()
VALKEY_URL = os.environ.get("FINRAG_TEST_VALKEY_URL", "").strip()
VALKEY_PASSWORD = os.environ.get("FINRAG_TEST_VALKEY_PASSWORD", "").strip()

pytestmark = pytest.mark.skipif(
    not (PG_DSN and VALKEY_URL),
    reason="T2c arq 端到端需要 FINRAG_TEST_{VALKEY_URL,VALKEY_PASSWORD,PG_DSN}（默认跳过）",
)

_REPO = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SUFFIX = f"{os.getpid()}_{random.randint(0, 0xFFFF):04x}"
_QUEUE = f"finrag:ingest:test:{_SUFFIX}"


def _local_data_dir() -> Path:
    override = os.environ.get("FINRAG_LOCAL_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve() / "data"
    sibling = _REPO.parent / "finrag-saturn-local"
    return (sibling if sibling.is_dir() else _REPO) / "data"


# 测试素材落 D 盘工作区（禁写 C 盘），会话后清理。
_WORK_DIR = _local_data_dir() / "tmp" / f"t2c-arq-{_SUFFIX}"
_ALL_TABLES = (
    "documents", "files", "chunks", "index_state", "sessions", "messages",
    "users", "password_history", "auth_sessions", "grants",
    "audit_events", "audit_chain_head",
)

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
)


def _db_name() -> str:
    return urlparse(PG_DSN).path.lstrip("/")


@pytest.fixture(scope="session")
def _schema() -> None:
    from alembic import command
    from alembic.config import Config

    db = _db_name()
    assert db.startswith("finrag_t2a"), (
        "T2c arq 端到端只允许演练库 finrag_t2a*（检查 FINRAG_TEST_PG_DSN）"
    )
    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(_REPO, "alembic"))
    command.upgrade(cfg, "head")


def _build_stack() -> tuple[PgStore, IngestService]:
    """真实 store/index/ingest：TextLoader 解析 .txt，向量路径关闭。"""
    from finrag_saturn.adapters.parsers.text import TextLoader
    from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
    from finrag_saturn.core.ingest.loaders import LoaderRegistry
    from finrag_saturn.types import ChunkPolicy

    store = PgStore(PG_DSN, pool_min=2, pool_max=8)
    registry = LoaderRegistry()
    registry.register(TextLoader())
    chunker = FixedWindowChunker(ChunkPolicy(size=200, overlap=40, min_chunk_chars=0))
    index = HybridIndex(store=store, embedder=None, prefix_enabled=False)
    ingest = IngestService(
        loaders=registry,
        chunker=chunker,
        indexer=index,
        store=store,
        policy=chunker.policy,
        audit_logger=store,
        temp_dir=str(_WORK_DIR),
    )
    return store, ingest


def _settings() -> Settings:
    return Settings(
        env="dev",
        data_dir=str(_WORK_DIR),
        db_path=str(_WORK_DIR / "unused.db"),
        queue_backend="arq",
        store_backend="postgres",
        pg_dsn=PG_DSN,
        valkey_url=VALKEY_URL,
        valkey_password=VALKEY_PASSWORD,
        ingest_queue=_QUEUE,
        ingest_job_timeout=60.0,
        api_key="test",
    )


@pytest.fixture()
def stack(_schema):
    """每用例：清库 → 建栈 → 结束后关闭 runner/store 并清理 Valkey 键。"""
    import psycopg

    _WORK_DIR.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(PG_DSN) as conn:
        conn.execute(
            "TRUNCATE TABLE " + ", ".join(_ALL_TABLES) + " RESTART IDENTITY CASCADE"
        )
        conn.execute(
            "INSERT INTO audit_chain_head (id, last_seq, last_hash) "
            "VALUES (1, 0, '') ON CONFLICT (id) DO NOTHING"
        )
    store, ingest = _build_stack()
    runner = ArqIngestRunner(ingest, settings=_settings())
    yield store, ingest, runner
    runner.shutdown()
    _teardown_valkey(store)
    store.close()
    # 测试素材落仓库 data/tmp（禁写 C 盘）；会话级唯一目录，用后即删。
    shutil.rmtree(_WORK_DIR, ignore_errors=True)


def _teardown_valkey(store: PgStore) -> None:
    """只删本会话的队列键与本文档相关 arq 键（绝不 flush 整库）。"""
    import redis
    from arq.connections import job_key_prefix, result_key_prefix
    from arq.worker import in_progress_key_prefix, retry_key_prefix

    parsed = urlparse(VALKEY_URL)
    client = redis.Redis(
        host=parsed.hostname or "127.0.0.1",
        port=parsed.port or 6379,
        db=0 if not parsed.path or parsed.path == "/" else int(parsed.path.lstrip("/")),
        password=VALKEY_PASSWORD or None,
    )
    try:
        keys: list[str] = [_QUEUE]
        for doc in store.list_documents():
            keys.extend(
                [
                    job_key_prefix + job_id_for(doc.id),
                    result_key_prefix + job_id_for(doc.id),
                    retry_key_prefix + job_id_for(doc.id),
                    in_progress_key_prefix + job_id_for(doc.id),
                ]
            )
        client.delete(*keys)
    finally:
        client.close()


def _burst_worker(ingest: IngestService, store: PgStore, *, max_jobs: int = 1,
                  burst: bool = True):
    """同进程 worker：复用真实 WorkerSettings 形态与 ingest_document。

    burst=True 队列清空即退出（须在投递后启动）；burst=False 常驻轮询，
    由调用方经 ``loop.call_soon_threadsafe(worker.handle_sig, SIGTERM)`` 停止。
    """
    from arq.worker import create_worker

    from finrag_saturn.worker import WorkerSettings

    async def _startup(ctx: dict) -> None:
        ctx["ingest"] = ingest
        ctx["store"] = store

    return create_worker(
        WorkerSettings,
        burst=burst,
        max_burst_jobs=max_jobs,
        queue_name=_QUEUE,
        redis_settings=redis_settings_from(_settings()),
        on_startup=_startup,
        on_shutdown=None,
    )


def _wait_terminal(store: PgStore, document_id: str, timeout: float = 90.0):
    # 30s 在演练库 WAL 拥塞（并发全量套件/生产重接入）下曾连续超时；90s 仍远
    # 低于作业超时，只影响测试等待上限，不放宽任何产品语义。
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        doc = store.get_document(document_id)
        if doc is not None and doc.parse_status.value in {"indexed", "failed"}:
            return doc
        time.sleep(0.2)
    raise AssertionError(f"文档未在 {timeout}s 内进入终态：{document_id}")


def _queue_size() -> int:
    from urllib.parse import urlparse as _parse

    import redis

    parsed = _parse(VALKEY_URL)
    client = redis.Redis(
        host=parsed.hostname or "127.0.0.1",
        port=parsed.port or 6379,
        db=0 if not parsed.path or parsed.path == "/" else int(parsed.path.lstrip("/")),
        password=VALKEY_PASSWORD or None,
    )
    try:
        return int(client.zcard(_QUEUE))
    finally:
        client.close()


# ---------------------------------------------------------------------------
# 端到端：入队 → burst worker 消费 → 文档 indexed
# ---------------------------------------------------------------------------
def test_enqueue_consume_end_to_end(stack) -> None:
    store, ingest, runner = stack
    source = _WORK_DIR / "三季报.txt"
    source.write_text(_TEXT, encoding="utf-8")

    document_id, deduplicated = runner.enqueue(str(source), corpus_id="research")
    assert deduplicated is False
    doc = store.get_document(document_id)
    assert doc is not None and doc.parse_status.value == "pending"
    assert _queue_size() == 1

    _burst_worker(ingest, store).run()

    doc = _wait_terminal(store, document_id)
    assert doc.parse_status.value == "indexed"
    assert doc.version == 1
    assert store.count_chunks("research") > 0
    # 作业完成后：队列清空、job key 删除、keep_result=0 → 不写 result key。
    assert _queue_size() == 0
    import redis
    from arq.connections import result_key_prefix

    parsed = urlparse(VALKEY_URL)
    client = redis.Redis(
        host=parsed.hostname or "127.0.0.1", port=parsed.port or 6379,
        db=0 if not parsed.path or parsed.path == "/" else int(parsed.path.lstrip("/")),
        password=VALKEY_PASSWORD or None,
    )
    try:
        assert not client.exists(result_key_prefix + job_id_for(document_id))
    finally:
        client.close()


def test_concurrent_enqueue_deduplicates_to_single_job(stack) -> None:
    store, ingest, runner = stack
    source = _WORK_DIR / "三季报.txt"
    source.write_text(_TEXT, encoding="utf-8")

    results: list[tuple[str, bool]] = []
    barrier = threading.Barrier(4)

    def _submit() -> None:
        barrier.wait()
        results.append(runner.enqueue(str(source), corpus_id="research"))

    threads = [threading.Thread(target=_submit) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30.0)
    assert not any(t.is_alive() for t in threads)
    ids = {document_id for document_id, _ in results}
    assert len(ids) == 1
    assert [flag for _, flag in results].count(False) == 1  # 恰一次真实投递
    document_id = ids.pop()
    assert _queue_size() == 1
    assert store.count_documents("research") == 1

    _burst_worker(ingest, store).run()
    doc = _wait_terminal(store, document_id)
    assert doc.parse_status.value == "indexed"


def test_resubmit_after_terminal_produces_new_job(stack) -> None:
    """终态后重提：keep_result=0 保证同 job id 立即可重投，版本 +1。"""
    store, ingest, runner = stack
    source = _WORK_DIR / "三季报.txt"
    source.write_text(_TEXT, encoding="utf-8")

    document_id, _ = runner.enqueue(str(source), corpus_id="research")
    _burst_worker(ingest, store).run()
    assert _wait_terminal(store, document_id).version == 1
    assert _queue_size() == 0

    # 重提（正文变化，模拟新版本上传）。
    source.write_text("风险提示：公司新增银行授信额度五亿元。", encoding="utf-8")
    resubmitted, deduplicated = runner.enqueue(str(source), corpus_id="research")
    assert (resubmitted, deduplicated) == (document_id, False)  # 新作业
    assert _queue_size() == 1

    _burst_worker(ingest, store).run()
    doc = _wait_terminal(store, document_id)
    assert doc.parse_status.value == "indexed"
    assert doc.version == 2
    chunks = [chunk for chunk, _, _ in store.load_chunks()]
    assert chunks and all("授信额度" in chunk.text for chunk in chunks)


def test_duplicate_submit_while_inflight_keeps_attempt_and_single_job(stack) -> None:
    """重复异步提交（worker 消费前）：不扰动在飞 attempt、不产生第二个作业。

    修复前的偏差：第二次 enqueue 无条件 prepare，把行重写 PENDING 并覆盖
    attempt 快照（base_status 由 indexed 变 pending），后续中断恢复的基准
    随之丢失；本用例端到端固化「enqueue 先去重、不扰动在飞 attempt」。
    """
    store, ingest, runner = stack
    source = _WORK_DIR / "三季报.txt"
    source.write_text(_TEXT, encoding="utf-8")

    # 先完整接入至 INDEXED，为重提建立 attempt 基准（上一成功版本）。
    first_id, _ = runner.enqueue(str(source), corpus_id="research")
    _burst_worker(ingest, store).run()
    assert _wait_terminal(store, first_id).version == 1

    # 终态后重提：行回 PENDING、attempt 基准 = indexed、单作业在飞。
    resubmit_id, deduplicated = runner.enqueue(str(source), corpus_id="research")
    assert (resubmit_id, deduplicated) == (first_id, False)
    row = store.get_document(first_id)
    assert row is not None
    attempt = dict(row.meta["_ingest"]["attempt"])
    assert attempt["base_status"] == "indexed"
    assert _queue_size() == 1

    # worker 消费前的重复提交：同 id、deduplicated、attempt 原样、队列仍 1。
    duplicate_id, duplicate_flag = runner.enqueue(str(source), corpus_id="research")
    assert (duplicate_id, duplicate_flag) == (first_id, True)
    row = store.get_document(first_id)
    assert row is not None
    assert row.parse_status.value == "pending"
    assert row.meta["_ingest"]["attempt"] == attempt
    assert _queue_size() == 1  # 不产生第二个作业

    _burst_worker(ingest, store).run()
    doc = _wait_terminal(store, first_id)
    assert doc.parse_status.value == "indexed"
    assert doc.version == 2  # 仍按重提版本 +1 完成


def test_run_sync_end_to_end_with_background_worker(stack) -> None:
    """同步路径：投递 → 后台常驻 worker 消费 → run_sync 轮询至终态返回。

    burst 模式队列为空即退出，先于 enqueue 启动会竞态退出，故用常驻
    worker；worker 在其线程内创建（loop 线程亲和正确），结束后经
    call_soon_threadsafe(handle_sig, SIGTERM) 优雅停止。
    """
    import signal

    store, ingest, runner = stack
    source = _WORK_DIR / "三季报.txt"
    source.write_text(_TEXT, encoding="utf-8")

    holder: list = []

    def _run() -> None:
        holder.append(_burst_worker(ingest, store, burst=False))
        holder[0].run()

    thread = threading.Thread(target=_run)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not holder and time.monotonic() < deadline:
        time.sleep(0.05)
    worker = holder[0]
    try:
        document_id = runner.run_sync(
            str(source), corpus_id="research", timeout=60.0
        )
        doc = store.get_document(document_id)
        assert doc is not None
        assert doc.parse_status.value == "indexed"
        assert doc.version == 1
    finally:
        worker.loop.call_soon_threadsafe(worker.handle_sig, signal.SIGTERM)
        thread.join(30.0)
    assert not thread.is_alive()


def test_recover_requeues_pending_then_worker_consumes(stack) -> None:
    """模拟 API 重启恢复：PENDING 行重投 → burst worker 消费至 indexed。"""
    store, ingest, runner = stack
    source = _WORK_DIR / "三季报.txt"
    source.write_text(_TEXT, encoding="utf-8")
    # 直接 prepare（模拟上一进程崩溃：行 PENDING、作业从未投递）。
    document_id = ingest.prepare(str(source), corpus_id="research")

    resumed = runner.recover()
    assert resumed == [document_id]
    assert _queue_size() == 1

    _burst_worker(ingest, store).run()
    doc = _wait_terminal(store, document_id)
    assert doc.parse_status.value == "indexed"
