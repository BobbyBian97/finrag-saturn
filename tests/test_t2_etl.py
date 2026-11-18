"""T2a ETL（SQLite → PG）集成测试：造数 → 迁移 → 行数/哈希链校验 → 幂等重放。

默认 skip：需要 FINRAG_TEST_PG_DSN 指向测试库（finrag_t2a_test，已建
Alembic 基线）。源库为临时 SQLite（tmp_path，D 盘），不触碰任何生产库。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import pytest

pytest.importorskip("psycopg_pool")
pytest.importorskip("alembic")

from finrag_saturn.adapters.stores.pg_store import PgStore, redact_dsn  # noqa: E402
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore  # noqa: E402
from finrag_saturn.types import (  # noqa: E402
    AuditEvent,
    AuthSession,
    ChatMessage,
    Citation,
    DataLevel,
    Document,
    ParseStatus,
    PermissionGrant,
    StoredFile,
    User,
)

PG_DSN = os.environ.get("FINRAG_TEST_PG_DSN", "").strip()
pytestmark = pytest.mark.skipif(
    not PG_DSN, reason="需要 FINRAG_TEST_PG_DSN 指向测试库（finrag_t2a_test）"
)

_REPO = Path(__file__).resolve().parents[1]


def _load_etl():
    spec = importlib.util.spec_from_file_location(
        "t2_etl_sqlite_to_pg", _REPO / "scripts" / "t2_etl_sqlite_to_pg.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def _schema() -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(_REPO / "alembic"))
    command.upgrade(cfg, "head")


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def _build_source(path: Path) -> SqliteStore:
    """临时源库：多用户 + 授权 + 文件 + 文档 + 会话 + 真实审计哈希链。"""
    store = SqliteStore(str(path))
    moment = datetime.now(timezone.utc)

    store.save_user(User(id="u1", username="alice", dept="risk", role="sysadmin"))
    store.save_user(User(id="u2", username="bob", role="analyst"))
    store.save_user(User(id="u3", username="carol", role="auditor", disabled=True))
    store.set_password("u1", "hash-a1", must_change_password=True)
    store.add_password_history("u1", "hash-a0", changed_at=_iso(moment))
    store.add_password_history("u1", "hash-a1", changed_at=_iso(moment))
    store.save_auth_session(
        AuthSession(
            token_hash="t1", user_id="u1", created_at=_iso(moment),
            expires_at=_iso(moment + timedelta(hours=8)),
            last_seen_at=_iso(moment),
        )
    )
    store.save_grant(
        PermissionGrant(
            subject="anonymous", subject_type="role",
            corpus_id="*", data_level=DataLevel.PUBLIC,
        )
    )
    store.add_grant(
        PermissionGrant(
            subject="risk", subject_type="dept", corpus_id="research"
        )
    )

    file_record = StoredFile(
        id="f1", sha256="b" * 64, storage_backend="minio",
        storage_key="finrag/f1", original_name="年报.pdf",
        content_type="application/pdf", size_bytes=1024, created_by="u1",
    )
    store.save_file(file_record)
    doc = Document(
        id="doc-1", corpus_id="research", title="2025 年报",
        source_uri="s/annual.pdf", format="pdf",
        data_level=DataLevel.INTERNAL, parse_status=ParseStatus.INDEXED,
        meta={"year": 2025}, created_by="u1", file_id="f1", sha256="b" * 64,
    )
    store.save_document(doc)

    session_id = store.create("u1", title="年报问答")
    store.append_message(session_id, ChatMessage(role="user", content="营收?"))
    store.append_message(
        session_id,
        ChatMessage(
            role="assistant", content="见 [1]",
            citations=[Citation(doc_id="doc-1", title="2025 年报", page=3)],
            refused=False, latency_ms=88.5,
        ),
    )

    # 真实审计链（走 log() 哈希链），含中文 detail 验证字节级一致性。
    for n in range(12):
        store.log(
            AuditEvent(
                id=f"evt-{n:02d}", ts=_iso(moment + timedelta(seconds=n)),
                user_id=f"u{(n % 3) + 1}", action="QUERY", resource="qa",
                detail={"n": n, "问题": "中文 detail", "score": n / 10},
                outcome="ok" if n % 2 else "refused",
            )
        )
    return store


def _run_etl(argv: list[str]) -> int:
    module = _load_etl()
    return module.main(argv)


def _report_files(report_dir: Path) -> list[Path]:
    return sorted(report_dir.glob("etl-report-*.json"))


def test_etl_apply_verify_and_idempotent_replay(tmp_path, _schema) -> None:
    source_db = tmp_path / "source.db"
    store = _build_source(source_db)
    source_head = store.audit_chain_status()
    assert source_head[0] is True, source_head[1]
    report_dir = tmp_path / "t2"

    etl = _load_etl()
    snapshot_rows = etl.read_counts(sqlite3.connect(str(source_db)))

    # 第一轮：dry-run 只读源、不写目标。
    rc = _run_etl(
        ["--source", str(source_db), "--dsn", PG_DSN, "--report-dir", str(report_dir)]
    )
    assert rc == 0

    # 第二轮：--apply。
    rc = _run_etl(
        [
            "--source", str(source_db), "--dsn", PG_DSN, "--apply",
            "--report-dir", str(report_dir),
        ]
    )
    assert rc == 0

    pg = PgStore(PG_DSN, pool_min=1, pool_max=4)
    try:
        ok, message = pg.audit_chain_status()
        assert ok, message
        assert "12 条" in message

        # 行数与内容对账。
        assert [u.username for u in pg.list_users()] == ["alice", "bob", "carol"]
        assert pg.get_user_security("u1")["password_hash"] == "hash-a1"
        assert len(pg.list_password_history("u1")) == 2
        assert pg.get_auth_session("t1").user_id == "u1"
        assert {g.subject for g in pg.list_grants()} == {"anonymous", "risk"}
        assert pg.get_file("f1").original_name == "年报.pdf"
        assert pg.count_documents_by_file("f1") == 1
        migrated = pg.get_document("doc-1")
        assert migrated.title == "2025 年报" and migrated.meta == {"year": 2025}
        assert migrated.parse_status == ParseStatus.INDEXED
        session = pg.list_sessions("u1")[0]
        history = pg.history(session.id)
        assert [m.role for m in history] == ["user", "assistant"]
        assert history[1].citations[0].doc_id == "doc-1"
        assert history[1].latency_ms == 88.5
        events = pg.query(limit=100)
        assert len(events) == 12
        assert events[0].detail["问题"] == "中文 detail"

        # chunks/vectors/index_state 不迁移。
        assert pg.count_chunks() == 0
        assert pg.list_index_stats() == []
    finally:
        pg.close()

    reports = _report_files(report_dir)
    assert reports
    first = json.loads(reports[-1].read_text(encoding="utf-8"))
    assert first["applied"] is True
    assert first["chain"]["match"] is True
    assert first["row_counts"] == snapshot_rows
    assert first["chain"]["source_checksum"] == first["chain"]["target_checksum"]
    # DSN 脱敏：口令绝不出现在报告里（password_history 表名不含口令本体）。
    secret = urlparse(PG_DSN).password or ""
    if secret:
        assert secret not in json.dumps(first)
    assert first["target_dsn"] == redact_dsn(PG_DSN)
    assert first["target_dsn"].startswith("postgresql://")
    assert "@" in first["target_dsn"]

    # 第三轮：幂等重放（TRUNCATE + 全量重放）后校验和不变。
    rc = _run_etl(
        [
            "--source", str(source_db), "--dsn", PG_DSN, "--apply",
            "--report-dir", str(report_dir),
        ]
    )
    assert rc == 0
    pg = PgStore(PG_DSN, pool_min=1, pool_max=2)
    try:
        ok, message = pg.audit_chain_status()
        assert ok and "12 条" in message
        assert pg.count_documents() == 1
        assert len(pg.list_users()) == 3
    finally:
        pg.close()
    replay = json.loads(_report_files(report_dir)[-1].read_text(encoding="utf-8"))
    assert replay["chain"]["source_checksum"] == first["chain"]["source_checksum"]
    assert replay["chain"]["target_checksum"] == first["chain"]["source_checksum"]

    store.close()


def test_etl_refuses_production_target(tmp_path, _schema) -> None:
    source_db = tmp_path / "source.db"
    store = _build_source(source_db)
    rc = _run_etl(
        [
            "--source", str(source_db),
            "--dsn", "postgresql://finrag:secret@127.0.0.1:5432/finrag",
            "--apply",
            "--report-dir", str(tmp_path / "t2"),
        ]
    )
    assert rc == 2
    store.close()


def test_etl_aborts_on_tampered_source(tmp_path, _schema) -> None:
    source_db = tmp_path / "tampered.db"
    store = _build_source(source_db)
    # 直接改审计行模拟源被篡改（绕过 log() 哈希链）。
    conn = sqlite3.connect(str(source_db))
    conn.execute("UPDATE audit_events SET detail = '{\"x\": 1}' WHERE rowid = 2")
    conn.commit()
    conn.close()
    rc = _run_etl(
        [
            "--source", str(source_db), "--dsn", PG_DSN, "--apply",
            "--report-dir", str(tmp_path / "t2"),
        ]
    )
    assert rc == 4
    store.close()
