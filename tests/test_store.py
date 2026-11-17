"""SQLite 存储（F-03/07/09/10/11）：实体往返、迁移、会话与审计哈希链。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.exceptions import NotFoundError
from finrag_saturn.types import (
    AuditEvent,
    AuthSession,
    ChatMessage,
    Chunk,
    Citation,
    DataLevel,
    Document,
    ParseStatus,
    PermissionGrant,
    StoredFile,
    User,
)


def _iso(moment: datetime) -> str:
    return moment.isoformat()


@pytest.fixture()
def store(tmp_path) -> SqliteStore:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    yield store
    store.close()


def _doc(doc_id: str = "d1") -> Document:
    return Document(
        id=doc_id,
        corpus_id="research",
        title="三季报",
        source_uri="research/三季报.txt",
        format="txt",
        data_level=DataLevel.SENSITIVE,
        created_by="admin",
    )


def test_document_roundtrip_and_status(store) -> None:
    doc = _doc()
    store.save_document(doc)
    loaded = store.get_document("d1")
    assert loaded is not None
    assert loaded.created_at is not None
    assert loaded.data_level is DataLevel.SENSITIVE
    assert store.find_document_by_source("research", "research/三季报.txt") is not None
    assert store.find_document_by_source("other", "research/三季报.txt") is None

    store.update_parse_status("d1", ParseStatus.FAILED, error="坏文件", error_type="IngestError")
    failed = store.get_document("d1")
    assert failed is not None and failed.parse_status is ParseStatus.FAILED
    assert failed.meta["error"] == "坏文件"

    with pytest.raises(NotFoundError):
        store.update_parse_status("missing", ParseStatus.PARSING)


def test_delete_document_if_terminal_only_deletes_terminal_rows(store) -> None:
    for status in (ParseStatus.PENDING, ParseStatus.PARSING, ParseStatus.INDEXING):
        doc = _doc(f"doc-{status.value}")
        doc.parse_status = status
        store.save_document(doc)
        assert store.delete_document_if_terminal(doc.id) is False
        kept = store.get_document(doc.id)
        assert kept is not None and kept.parse_status is status

    indexed = _doc("doc-indexed")
    indexed.parse_status = ParseStatus.INDEXED
    store.save_document(indexed)
    assert store.delete_document_if_terminal("doc-indexed") is True
    assert store.get_document("doc-indexed") is None

    failed = _doc("doc-failed")
    failed.parse_status = ParseStatus.FAILED
    store.save_document(failed)
    assert store.delete_document_if_terminal("doc-failed") is True
    assert store.get_document("doc-failed") is None

    # 不存在：返回 False，不抛异常。
    assert store.delete_document_if_terminal("missing-doc") is False
    # 非终态三行仍在，终态两行已删除。
    assert store.count_documents() == 3
    assert {doc.parse_status for doc in store.list_documents()} == {
        ParseStatus.PENDING,
        ParseStatus.PARSING,
        ParseStatus.INDEXING,
    }


def test_chunks_vectors_and_delete(store) -> None:
    store.save_document(_doc())
    chunks = [
        Chunk(id="d1-0000", doc_id="d1", seq=0, text="营业收入12.5亿元", page=1),
        Chunk(id="d1-0001", doc_id="d1", seq=1, text="净利润3.2亿元", is_table=True),
    ]
    store.save_chunks(chunks, corpus_id="research", data_level="sensitive")
    store.save_vectors(
        {"d1-0000": [0.1, 0.2, 0.3], "d1-0001": [0.4, 0.5, 0.6]}
    )

    loaded = store.load_chunks()
    assert [(c.id, corpus, level) for c, corpus, level in loaded] == [
        ("d1-0000", "research", "sensitive"),
        ("d1-0001", "research", "sensitive"),
    ]
    assert loaded[1][0].is_table is True
    assert store.load_vectors()["d1-0000"] == pytest.approx([0.1, 0.2, 0.3])
    assert store.count_chunks("research") == 2

    removed = store.delete_chunks("d1")
    assert set(removed) == {"d1-0000", "d1-0001"}
    assert store.load_chunks() == [] and store.load_vectors() == {}


def test_sessions_and_message_roundtrip(store) -> None:
    session_id = store.create("admin", title="投研会话")
    session = store.get_session(session_id)
    assert session is not None and session.title == "投研会话"
    assert [s.id for s in store.list_sessions("admin")] == [session_id]
    assert store.list_sessions("other") == []

    store.append_message(session_id, ChatMessage(role="user", content="问题"))
    store.append_message(
        session_id,
        ChatMessage(
            role="assistant",
            content="回答[1]",
            citations=[Citation(doc_id="d1", title="三季报", page=2, snippet="片段")],
            refused=False,
            latency_ms=12.5,
        ),
    )
    history = store.history(session_id)
    assert [m.role for m in history] == ["user", "assistant"]
    assert history[1].citations[0].title == "三季报"
    assert history[1].latency_ms == 12.5

    store.delete(session_id)
    assert store.get_session(session_id) is None
    assert store.history(session_id) == []
    with pytest.raises(NotFoundError):
        store.append_message(session_id, ChatMessage(role="user", content="x"))


def test_users_and_grants(store) -> None:
    store.save_user(User(id="u1", username="alice", dept="投研部", role="analyst"))
    user = store.get_user_by_username("alice")
    assert user is not None and user.dept == "投研部"
    assert [u.username for u in store.list_users()] == ["alice"]

    grant = PermissionGrant(subject="analyst", corpus_id="research")
    store.add_grant(grant)
    store.add_grant(
        PermissionGrant(
            subject="投研部",
            corpus_id="deal",
            data_level=DataLevel.SENSITIVE,
            subject_type="dept",
        )
    )
    grants = store.list_grants()
    assert len(grants) == 2
    assert {g.corpus_id for g in grants} == {"research", "deal"}


def test_audit_query_and_prune(store) -> None:
    store.log(AuditEvent(id="old", ts="2000-01-01T00:00:00+00:00", user_id="u1", action="QUERY"))
    store.log(AuditEvent(id="new", ts="2026-11-12T00:00:00+00:00", user_id="u1", action="ANSWER"))

    assert [e.id for e in store.query(user_id="u1")] == ["new", "old"]
    assert [e.id for e in store.query(action="ANSWER")] == ["new"]
    assert [e.id for e in store.query(since="2026-01-01")] == ["new"]

    assert store.prune_audit(30) == 1
    assert [e.id for e in store.query()] == ["new"]
    assert store.prune_audit(0) == 0


def test_auth_user_security_fields_and_password_history(store) -> None:
    store.save_user(User(id="u1", username="alice", role="sysadmin"))
    security = store.get_user_security("u1")
    assert security is not None
    assert security["password_hash"] == ""
    assert security["must_change_password"] is False
    assert security["failed_attempts"] == 0 and security["locked_until"] is None

    store.set_password("u1", "hash-v1", must_change_password=True)
    security = store.get_user_security("u1")
    assert security["password_hash"] == "hash-v1"
    assert security["must_change_password"] is True
    assert security["password_changed_at"] is not None

    # save_user 仅更新公开字段，不触碰安全字段（防止引导覆盖已有密码）。
    store.save_user(User(id="u1", username="alice", dept="投研部", role="sysadmin"))
    security = store.get_user_security("u1")
    assert security["password_hash"] == "hash-v1"
    assert security["must_change_password"] is True
    assert store.get_user_by_id("u1").dept == "投研部"

    store.update_user_security("u1", must_change_password=False, failed_attempts=2)
    security = store.get_user_security("u1")
    assert security["must_change_password"] is False
    assert security["failed_attempts"] == 2

    store.reset_login_failure("u1", last_login_at="2026-11-13T00:00:00+00:00")
    security = store.get_user_security("u1")
    assert security["failed_attempts"] == 0
    assert security["last_login_at"] == "2026-11-13T00:00:00+00:00"

    for _ in range(4):
        state = store.record_login_failure("u1", max_failures=5, lock_minutes=30)
        assert state["locked_until"] is None
    state = store.record_login_failure("u1", max_failures=5, lock_minutes=30)
    assert state["failed_attempts"] == 5 and state["locked_until"] is not None
    store.reset_login_failure("u1")
    assert store.get_user_security("u1")["locked_until"] is None

    store.add_password_history("u1", "hash-v1")
    store.add_password_history("u1", "hash-v2")
    assert store.list_password_history("u1", limit=5) == ["hash-v2", "hash-v1"]
    assert store.list_password_history("u1", limit=1) == ["hash-v2"]

    # 历史仅保留最近 5 条，防止无限增长。
    for index in range(3, 9):
        store.add_password_history("u1", f"hash-v{index}")
    assert store.list_password_history("u1", limit=10) == [
        "hash-v8",
        "hash-v7",
        "hash-v6",
        "hash-v5",
        "hash-v4",
    ]

    with pytest.raises(NotFoundError):
        store.set_password("missing", "hash")
    with pytest.raises(NotFoundError):
        store.record_login_failure("missing", max_failures=5, lock_minutes=30)


def test_auth_session_crud_prune_and_revoke(store) -> None:
    now = datetime.now(timezone.utc)

    def session(name: str, *, expires: datetime, last_seen: datetime) -> AuthSession:
        return AuthSession(
            token_hash=name,
            user_id="u1",
            created_at=_iso(now),
            expires_at=_iso(expires),
            last_seen_at=_iso(last_seen),
            scope="full",
        )

    store.save_auth_session(
        session("t1", expires=now + timedelta(hours=8), last_seen=now)
    )
    store.save_auth_session(
        session("t2", expires=now + timedelta(hours=7), last_seen=now)
    )
    loaded = store.get_auth_session("t1")
    assert loaded is not None and loaded.user_id == "u1" and loaded.scope == "full"
    assert store.get_auth_session("missing") is None

    store.touch_auth_session("t1", last_seen_at=_iso(now - timedelta(minutes=5)))
    assert store.get_auth_session("t1").last_seen_at == _iso(now - timedelta(minutes=5))

    store.save_auth_session(
        session("old-expired", expires=now - timedelta(minutes=1), last_seen=now)
    )
    store.save_auth_session(
        session(
            "old-idle",
            expires=now + timedelta(hours=8),
            last_seen=now - timedelta(minutes=31),
        )
    )
    removed = store.prune_auth_sessions(idle_minutes=30, now=_iso(now))
    assert removed == 2
    assert store.get_auth_session("old-expired") is None
    assert store.get_auth_session("old-idle") is None
    assert store.get_auth_session("t1") is not None

    store.save_auth_session(
        session("t3", expires=now + timedelta(hours=8), last_seen=now)
    )
    store.prune_user_auth_sessions("u1", keep=2)
    remaining = {
        row["token_hash"]
        for row in store._query(
            "SELECT token_hash FROM auth_sessions WHERE user_id = 'u1'"
        )
    }
    assert remaining == {"t2", "t3"}

    store.prune_user_auth_sessions("u1", keep=0)
    assert store._query("SELECT token_hash FROM auth_sessions") == []


def test_legacy_migration_role_and_audit_backfill(tmp_path) -> None:
    db_path = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE users (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL UNIQUE,
            dept TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT '',
            disabled INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE audit_events (
            id TEXT PRIMARY KEY,
            ts TEXT NOT NULL,
            user_id TEXT NOT NULL,
            action TEXT NOT NULL,
            resource TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '{}',
            outcome TEXT NOT NULL DEFAULT 'ok'
        );
        INSERT INTO users (id, username, dept, role, disabled)
            VALUES ('admin', 'admin', '', 'admin', 0);
        INSERT INTO audit_events (id, ts, user_id, action, resource, detail, outcome)
            VALUES ('e1', '2026-01-01T00:00:00+00:00', 'admin', 'QUERY', 'qa', '{"q": "一"}', 'ok');
        INSERT INTO audit_events (id, ts, user_id, action, resource, detail, outcome)
            VALUES ('e2', '2026-01-02T00:00:00+00:00', 'admin', 'ANSWER', 'qa', '{}', 'ok');
        """
    )
    conn.commit()
    conn.close()

    store = SqliteStore(db_path)
    try:
        user = store.get_user_by_username("admin")
        assert user is not None and user.role == "sysadmin"
        columns = {row[1] for row in store._query("PRAGMA table_info(users)")}
        assert {
            "password_hash",
            "password_changed_at",
            "must_change_password",
            "failed_attempts",
            "locked_until",
            "last_login_at",
        } <= columns
        audit_columns = {
            row[1] for row in store._query("PRAGMA table_info(audit_events)")
        }
        assert {"prev_hash", "hash"} <= audit_columns
        rows = store._query(
            "SELECT id, prev_hash, hash FROM audit_events ORDER BY rowid"
        )
        assert rows[0]["prev_hash"] == ""
        assert rows[1]["prev_hash"] == rows[0]["hash"]
        assert all(row["hash"] for row in rows)
        ok, message = store.audit_chain_status()
        assert ok, message
        assert store.verify_audit_chain() is True
        tables = {
            row[0]
            for row in store._query("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"password_history", "auth_sessions"} <= tables
        first_hash = rows[1]["hash"]
    finally:
        store.close()

    # 重复打开保持幂等且不改变已有哈希链。
    reopened = SqliteStore(db_path)
    try:
        assert reopened._query(
            "SELECT hash FROM audit_events WHERE id = 'e2'"
        )[0]["hash"] == first_hash
        assert reopened.get_user_by_username("admin").role == "sysadmin"
    finally:
        reopened.close()


def test_audit_hash_chain_detects_tampering(store) -> None:
    store.log(
        AuditEvent(id="a1", ts="2026-11-13T00:00:00+00:00", user_id="u1", action="QUERY")
    )
    store.log(
        AuditEvent(id="a2", ts="2026-11-13T00:01:00+00:00", user_id="u1", action="ANSWER")
    )
    store.log(
        AuditEvent(id="a3", ts="2026-11-13T00:02:00+00:00", user_id="u1", action="REFUSAL")
    )
    ok, message = store.audit_chain_status()
    assert ok, message
    assert store.verify_audit_chain() is True

    conn = sqlite3.connect(store.db_path)
    conn.execute(
        "UPDATE audit_events SET detail = '{\"tampered\": true}' WHERE id = 'a2'"
    )
    conn.commit()
    conn.close()
    ok, message = store.audit_chain_status()
    assert not ok and "篡改" in message
    assert store.verify_audit_chain() is False

    conn = sqlite3.connect(store.db_path)
    conn.execute("UPDATE audit_events SET hash = 'deadbeef' WHERE id = 'a3'")
    conn.commit()
    conn.close()
    assert not store.verify_audit_chain()


def test_audit_hash_chain_detects_tail_truncation(tmp_path) -> None:
    db_path = str(tmp_path / "tail.db")
    store = SqliteStore(db_path)
    try:
        for index in range(3):
            store.log(
                AuditEvent(
                    id=f"t{index}",
                    ts=f"2026-11-13T00:0{index}:00+00:00",
                    user_id="u1",
                    action="QUERY",
                )
            )
        ok, message = store.audit_chain_status()
        assert ok, message

        conn = sqlite3.connect(db_path)
        conn.execute("DELETE FROM audit_events WHERE id = 't2'")
        conn.commit()
        conn.close()
        ok, message = store.audit_chain_status()
        assert not ok and "链头" in message
    finally:
        store.close()

    # 重新打开不得按剩余末条“自动修复”锚点，否则截断将永远无法发现。
    reopened = SqliteStore(db_path)
    try:
        assert reopened.verify_audit_chain() is False
        assert reopened.query(action="QUERY")
    finally:
        reopened.close()


def test_file_records_roundtrip_and_dedupe(store) -> None:
    sha = "a" * 64
    record = StoredFile(
        id="f1",
        sha256=sha,
        storage_backend="local",
        storage_key=f"finrag/{sha[:2]}/{sha}",
        original_name="报告.txt",
        content_type="text/plain",
        size_bytes=12,
        created_by="admin",
    )
    assert store.save_file(record) is True
    loaded = store.get_file("f1")
    assert loaded is not None
    assert loaded.sha256 == sha
    assert loaded.storage_backend == "local"
    assert loaded.original_name == "报告.txt"
    assert loaded.content_type == "text/plain"
    assert loaded.size_bytes == 12
    assert loaded.created_by == "admin"
    assert loaded.created_at is not None
    assert store.get_file_by_sha(sha, "local").id == "f1"
    assert store.get_file_by_sha(sha, "minio") is None

    duplicate = StoredFile(
        id="f2",
        sha256=sha,
        storage_backend="local",
        storage_key="finrag/aa/other",
        original_name="重复.txt",
    )
    assert store.save_file(duplicate) is False
    assert store.get_file("f2") is None
    assert store.get_file("f1").original_name == "报告.txt"

    other_backend = StoredFile(
        id="f3",
        sha256=sha,
        storage_backend="minio",
        storage_key=f"finrag/{sha[:2]}/{sha}",
        original_name="报告.txt",
    )
    assert store.save_file(other_backend) is True
    assert store.get_file_by_sha(sha, "minio").id == "f3"

    store.delete_file("f3")
    assert store.get_file("f3") is None


def test_document_file_link_and_reference_count(store) -> None:
    record = StoredFile(
        id="f1",
        sha256="b" * 64,
        storage_backend="local",
        storage_key="finrag/bb/" + "b" * 64,
        original_name="三季报.txt",
    )
    store.save_file(record)
    doc = _doc()
    doc.file_id = record.id
    doc.sha256 = record.sha256
    store.save_document(doc)

    loaded = store.get_document(doc.id)
    assert loaded is not None
    assert loaded.file_id == record.id
    assert loaded.sha256 == record.sha256
    assert store.count_documents_by_file(record.id) == 1
    store.delete_document(doc.id)
    assert store.count_documents_by_file(record.id) == 0


def test_legacy_documents_migration_adds_file_columns(tmp_path) -> None:
    db_path = str(tmp_path / "legacy-docs.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE documents (
            id TEXT PRIMARY KEY,
            corpus_id TEXT NOT NULL,
            title TEXT NOT NULL,
            source_uri TEXT NOT NULL,
            format TEXT NOT NULL,
            data_level TEXT NOT NULL,
            parse_status TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            meta TEXT NOT NULL DEFAULT '{}',
            effective_date TEXT,
            expiry_date TEXT,
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        INSERT INTO documents
            (id, corpus_id, title, source_uri, format, data_level, parse_status,
             version, meta, created_by, created_at)
        VALUES ('legacy', 'research', '旧报表', 'research/old.txt', 'txt',
                'internal', 'indexed', 1, '{}', 'admin', '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    store = SqliteStore(db_path)
    try:
        columns = {row[1] for row in store._query("PRAGMA table_info(documents)")}
        assert {"file_id", "sha256"} <= columns
        legacy = store.get_document("legacy")
        assert legacy is not None
        assert legacy.title == "旧报表" and legacy.version == 1
        assert legacy.file_id is None and legacy.sha256 is None
        indexes = {
            row["name"] for row in store._query("PRAGMA index_list(documents)")
        }
        assert "idx_documents_file" in indexes
        assert store.count_documents() == 1

        record = StoredFile(
            id="f-legacy",
            sha256="c" * 64,
            storage_backend="local",
            storage_key="finrag/cc/" + "c" * 64,
            original_name="旧报表.txt",
        )
        store.save_file(record)
        legacy.file_id = record.id
        legacy.sha256 = record.sha256
        store.save_document(legacy)
        assert store.count_documents_by_file(record.id) == 1
    finally:
        store.close()

    # 重复打开幂等：列与数据均保留。
    reopened = SqliteStore(db_path)
    try:
        columns = {row[1] for row in reopened._query("PRAGMA table_info(documents)")}
        assert {"file_id", "sha256"} <= columns
        reloaded = reopened.get_document("legacy")
        assert reloaded is not None and reloaded.file_id == "f-legacy"
        assert reopened.count_documents() == 1
    finally:
        reopened.close()
