"""T2c PG-gated 集成测试：documents 在飞同源唯一部分索引 + prepare 并发收敛。

默认 skip：仅在设置 ``FINRAG_TEST_PG_DSN``（指向演练库 finrag_t2a*，本文件
强制前缀校验，绝不写生产 finrag 库）时运行。schema 由 Alembic head 程序化
建立（等价 CLI ``alembic upgrade head``，含 t2c0001）。
"""
from __future__ import annotations

import os
import threading
from datetime import datetime, timezone

import pytest

pytest.importorskip("psycopg_pool")
pytest.importorskip("alembic")

from finrag_saturn.adapters.stores.pg_store import PgStore  # noqa: E402
from finrag_saturn.core.exceptions import ProviderError  # noqa: E402
from finrag_saturn.services.ingest_service import IngestService  # noqa: E402
from finrag_saturn.types import Document, ParseStatus  # noqa: E402

PG_DSN = os.environ.get("FINRAG_TEST_PG_DSN", "").strip()
pytestmark = pytest.mark.skipif(
    not PG_DSN, reason="需要 FINRAG_TEST_PG_DSN 指向演练库（finrag_t2a*）"
)

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ALL_TABLES = (
    "documents", "files", "chunks", "index_state", "sessions", "messages",
    "users", "password_history", "auth_sessions", "grants",
    "audit_events", "audit_chain_head",
)


def _db_name() -> str:
    from urllib.parse import urlparse

    return urlparse(PG_DSN).path.lstrip("/")


@pytest.fixture(scope="session")
def _schema() -> None:
    """Alembic head（t2a0001 + t2c0001）：等价 CLI alembic upgrade head。"""
    from alembic import command
    from alembic.config import Config

    db = _db_name()
    assert db.startswith("finrag_t2a"), (
        "T2c PG 集成测试只允许演练库 finrag_t2a*（检查 FINRAG_TEST_PG_DSN）"
    )
    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(_REPO, "alembic"))
    command.upgrade(cfg, "head")


@pytest.fixture()
def clean(_schema) -> PgStore:
    """每用例清库；独立连接池（并发用例另建第二池）。"""
    import psycopg

    with psycopg.connect(PG_DSN) as conn:
        conn.execute(
            "TRUNCATE TABLE " + ", ".join(_ALL_TABLES) + " RESTART IDENTITY CASCADE"
        )
        conn.execute(
            "INSERT INTO audit_chain_head (id, last_seq, last_hash) "
            "VALUES (1, 0, '') ON CONFLICT (id) DO NOTHING"
        )
    store = PgStore(PG_DSN, pool_min=2, pool_max=8)
    yield store
    store.close()


def _doc(doc_id: str, status: ParseStatus, corpus_id: str = "research") -> Document:
    return Document(
        id=doc_id,
        corpus_id=corpus_id,
        title=f"文档 {doc_id}",
        source_uri="s/同源.txt",
        format="txt",
        parse_status=status,
        created_at=datetime.now(timezone.utc).isoformat(),
    )


def test_partial_unique_index_present(clean: PgStore) -> None:
    with clean.pool.connection() as conn:
        rows = conn.execute(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE indexname = 'uq_documents_active_source'"
        ).fetchall()
    assert rows, "缺少 t2c0001 部分唯一索引"
    definition = rows[0]["indexdef"]
    assert "UNIQUE INDEX" in definition
    assert "corpus_id, source_uri" in definition
    # PG 把谓词规范化为 parse_status = ANY(ARRAY[...])。
    for status in ("'pending'", "'parsing'", "'indexing'"):
        assert status in definition


def test_partial_unique_index_rejects_second_active_row(clean: PgStore) -> None:
    clean.save_document(_doc("d1", ParseStatus.PENDING))
    with pytest.raises(ProviderError) as excinfo:
        clean.save_document(_doc("d2", ParseStatus.PARSING))
    cause = excinfo.value.__cause__
    assert cause is not None and "uq_documents_active_source" in str(cause)
    # 库内仍只有一行 active。
    assert clean.count_documents("research") == 1


def test_partial_unique_index_allows_terminal_plus_active(clean: PgStore) -> None:
    """终态行不参与唯一性：历史版本与在飞新接入可并存。"""
    clean.save_document(_doc("d1", ParseStatus.INDEXED))
    clean.save_document(_doc("d2", ParseStatus.PENDING))  # 同源不同 id
    clean.save_document(_doc("d3", ParseStatus.FAILED))
    assert clean.count_documents("research") == 3
    # 跨语料同源不受影响。
    clean.save_document(_doc("d4", ParseStatus.PENDING, corpus_id="policy"))
    assert clean.count_documents() == 4


def _ing_service(store: PgStore) -> IngestService:
    from finrag_saturn.adapters.parsers.text import TextLoader
    from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
    from finrag_saturn.core.ingest.loaders import LoaderRegistry
    from finrag_saturn.types import ChunkPolicy

    registry = LoaderRegistry()
    registry.register(TextLoader())
    return IngestService(
        loaders=registry,
        chunker=FixedWindowChunker(
            ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
        ),
        indexer=None,  # type: ignore[arg-type] - prepare 不触达索引
        store=store,
    )


def test_concurrent_prepare_new_source_converges(clean: PgStore) -> None:
    """两线程（各自独立连接池）并发 prepare 同一新源 → 同一 id、恰好一行 active。"""
    source = "C:/data/三季报.txt"
    barrier = threading.Barrier(2)
    results: list[str] = []
    errors: list[BaseException] = []

    def _prepare() -> None:
        other = PgStore(PG_DSN, pool_min=1, pool_max=4)
        service = _ing_service(other)
        try:
            barrier.wait()
            results.append(service.prepare(source, corpus_id="research"))
        except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
            errors.append(exc)
        finally:
            other.close()

    threads = [threading.Thread(target=_prepare) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30.0)
    assert not errors, errors
    assert not any(t.is_alive() for t in threads)
    assert len(set(results)) == 1, f"并发 prepare 未收敛：{results}"
    docs = clean.list_documents(corpus_id="research")
    assert len(docs) == 1
    assert docs[0].id == results[0]
    assert docs[0].parse_status is ParseStatus.PENDING


def test_concurrent_prepare_resubmit_after_terminal_converges(
    clean: PgStore,
) -> None:
    """终态后两线程并发重提同源：同 id（条件更新分支），仍一行。"""
    service = _ing_service(clean)
    source = "C:/data/三季报.txt"
    first = service.prepare(source, corpus_id="research")
    doc = clean.get_document(first)
    assert doc is not None
    doc.parse_status = ParseStatus.INDEXED
    clean.save_document(doc)

    barrier = threading.Barrier(2)
    results: list[str] = []
    errors: list[BaseException] = []

    def _prepare() -> None:
        other = PgStore(PG_DSN, pool_min=1, pool_max=4)
        svc = _ing_service(other)
        try:
            barrier.wait()
            results.append(svc.prepare(source, corpus_id="research"))
        except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
            errors.append(exc)
        finally:
            other.close()

    threads = [threading.Thread(target=_prepare) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30.0)
    assert not errors, errors
    assert set(results) == {first}
    docs = clean.list_documents(corpus_id="research")
    assert len(docs) == 1
    assert docs[0].parse_status is ParseStatus.PENDING


def test_migration_downgrade_upgrade_roundtrip(_schema) -> None:
    """t2c0001 可 downgrade（索引移除）并再次 upgrade（约束恢复）。"""
    import psycopg
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(_REPO, "alembic"))
    try:
        command.downgrade(cfg, "t2a0001")
        with psycopg.connect(PG_DSN) as conn:
            rows = conn.execute(
                "SELECT indexname FROM pg_indexes "
                "WHERE indexname = 'uq_documents_active_source'"
            ).fetchall()
        assert rows == []
        command.upgrade(cfg, "head")
        with psycopg.connect(PG_DSN) as conn:
            rows = conn.execute(
                "SELECT indexname FROM pg_indexes "
                "WHERE indexname = 'uq_documents_active_source'"
            ).fetchall()
        assert rows
    finally:
        command.upgrade(cfg, "head")  # 无论如何恢复到 head
