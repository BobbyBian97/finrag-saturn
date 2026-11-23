"""PgStore 集成测试（T2a）。

默认 skip：仅在设置 ``FINRAG_TEST_PG_DSN``（指向测试库，如
finrag_t2a_test）时运行。测试库 schema 由 Alembic baseline 程序化建立
（等价 CLI ``alembic upgrade head``）。
"""
from __future__ import annotations

import base64
import os
import threading
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("psycopg_pool")
pytest.importorskip("alembic")

from finrag_saturn.adapters.stores.pg_store import PgStore, redact_dsn  # noqa: E402
from finrag_saturn.core.exceptions import NotFoundError, ProviderError  # noqa: E402
from finrag_saturn.core.protocols import (  # noqa: E402
    AuditChainStore,
    AuthStore,
    ChunkStore,
    DocumentStore,
    FileStore,
    GrantStore,
    PersistentStore,
    SessionStore,
)
from finrag_saturn.types import (  # noqa: E402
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

PG_DSN = os.environ.get("FINRAG_TEST_PG_DSN", "").strip()
pytestmark = pytest.mark.skipif(
    not PG_DSN, reason="需要 FINRAG_TEST_PG_DSN 指向测试库（finrag_t2a_test）"
)

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_ALL_TABLES = (
    "documents", "files", "chunks", "index_state", "sessions", "messages",
    "users", "password_history", "auth_sessions", "grants",
    "audit_events", "audit_chain_head",
)


# 3a：测试用 TOTP 加密主密钥（t3t0002 迁移必填；仅测试值）。
TEST_TOTP_ENC_KEY = base64.b64encode(b"A" * 32).decode()


@pytest.fixture(scope="session")
def _schema() -> None:
    """Alembic baseline：等价 CLI alembic upgrade head（可重复执行）。"""
    from alembic import command
    from alembic.config import Config

    # t3t0002 缺钥即中止（fail-closed）：临时注入测试钥，跑完还原进程环境。
    saved_key = os.environ.get("FINRAG_TOTP_ENC_KEY")
    if saved_key is None:
        os.environ["FINRAG_TOTP_ENC_KEY"] = TEST_TOTP_ENC_KEY
    try:
        cfg = Config()
        cfg.set_main_option("script_location", os.path.join(_REPO, "alembic"))
        command.upgrade(cfg, "head")
    finally:
        if saved_key is None:
            os.environ.pop("FINRAG_TOTP_ENC_KEY", None)
        else:
            os.environ["FINRAG_TOTP_ENC_KEY"] = saved_key


@pytest.fixture()
def store(_schema) -> PgStore:
    import psycopg

    # 每用例清库：单事务 TRUNCATE + 重置链头锚点（PgStore 幂等重建）。
    with psycopg.connect(PG_DSN) as conn:
        conn.execute(
            "TRUNCATE TABLE " + ", ".join(_ALL_TABLES) + " RESTART IDENTITY CASCADE"
        )
        conn.execute(
            "INSERT INTO audit_chain_head (id, last_seq, last_hash) "
            "VALUES (1, 0, '') ON CONFLICT (id) DO NOTHING"
        )
    pg = PgStore(PG_DSN, pool_min=2, pool_max=8)
    yield pg
    pg.close()


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _doc(doc_id: str = "d1", status: ParseStatus = ParseStatus.PENDING) -> Document:
    return Document(
        id=doc_id,
        corpus_id="research",
        title="文档",
        source_uri=f"s/{doc_id}.pdf",
        format="pdf",
        data_level=DataLevel.INTERNAL,
        parse_status=status,
        meta={"k": "v"},
    )


def _chunks(doc_id: str, count: int, tag: str) -> list[Chunk]:
    return [
        Chunk(id=f"{doc_id}-{tag}-{i}", doc_id=doc_id, seq=i, text=f"{tag} {i}")
        for i in range(count)
    ]


def _event(n: int) -> AuditEvent:
    return AuditEvent(
        id=f"e{n}", ts=_now(), user_id="u1", action="QUERY",
        resource="r", detail={"n": n, "中文": "值"},
    )


def test_protocol_conformance(store) -> None:
    for protocol in (
        DocumentStore, FileStore, ChunkStore, GrantStore,
        AuditChainStore, AuthStore, SessionStore, PersistentStore,
    ):
        assert isinstance(store, protocol), protocol.__name__


def test_users_and_security_fields(store) -> None:
    store.save_user(User(id="u1", username="alice", dept="risk", role="sysadmin"))
    store.save_user(User(id="u2", username="bob", role="analyst"))
    assert [u.username for u in store.list_users()] == ["alice", "bob"]
    assert store.get_user_by_username("alice").id == "u1"
    assert store.get_user_by_id("u2").username == "bob"
    assert store.get_user_by_id("ghost") is None

    store.set_password("u1", "h1", must_change_password=True)
    security = store.get_user_security("u1")
    assert security["password_hash"] == "h1" and security["must_change_password"]

    store.update_user_security(
        "u1", failed_attempts=2, locked_until=_iso(datetime.now(timezone.utc))
    )
    assert store.get_user_security("u1")["failed_attempts"] == 2

    state = store.record_login_failure("u1", max_failures=3, lock_minutes=30)
    assert state["failed_attempts"] == 3 and state["locked_until"]
    store.reset_login_failure("u1", last_login_at=_now())
    security = store.get_user_security("u1")
    assert security["failed_attempts"] == 0 and security["last_login_at"]

    store.add_password_history("u1", "h1", changed_at=_now())
    store.add_password_history("u1", "h2", changed_at=_now())
    store.add_password_history("u1", "h3", changed_at=_now())
    assert store.list_password_history("u1") == ["h3", "h2", "h1"]

    with pytest.raises(NotFoundError):
        store.set_password("ghost", "x")
    with pytest.raises(NotFoundError):
        store.record_login_failure("ghost", max_failures=3, lock_minutes=1)


def test_totp_fields_lifecycle(store) -> None:
    """T3：users.totp_* 列（t3t0001）读写与重放锚点单调推进。"""
    store.save_user(User(id="u1", username="alice", role="sysadmin"))
    assert store.get_user_totp("u1") == {
        "totp_secret": None,
        "totp_enabled": False,
        "totp_confirmed_at": None,
        "totp_last_step": None,
    }
    assert store.get_user_totp("ghost") is None

    store.set_user_totp_secret("u1", "KRSXG5CT")
    state = store.get_user_totp("u1")
    assert state["totp_secret"] == "KRSXG5CT" and not state["totp_enabled"]

    # 同一步只允许确认一次；低步不可回写。
    assert store.confirm_user_totp("u1", confirmed_at="t0", last_step=100) is True
    assert store.confirm_user_totp("u1", confirmed_at="t1", last_step=100) is False
    state = store.get_user_totp("u1")
    assert state["totp_enabled"] and state["totp_confirmed_at"] == "t0"
    assert state["totp_last_step"] == 100

    assert store.advance_totp_last_step("u1", 101) is True
    assert store.advance_totp_last_step("u1", 101) is False
    assert store.advance_totp_last_step("u1", 50) is False

    store.disable_user_totp("u1")
    assert store.get_user_totp("u1")["totp_secret"] is None
    assert store.get_user_totp("u1")["totp_enabled"] is False

    with pytest.raises(NotFoundError):
        store.set_user_totp_secret("ghost", "x")
    with pytest.raises(NotFoundError):
        store.disable_user_totp("ghost")


def test_auth_sessions_lifecycle(store) -> None:
    store.save_user(User(id="u1", username="alice"))
    moment = datetime.now(timezone.utc)
    session = AuthSession(
        token_hash="t1", user_id="u1", created_at=_iso(moment),
        expires_at=_iso(moment + timedelta(hours=8)),
        last_seen_at=_iso(moment),
    )
    store.save_auth_session(session)
    store.save_auth_session(
        AuthSession(
            token_hash="t2", user_id="u1", created_at=_iso(moment),
            expires_at=_iso(moment + timedelta(hours=8)),
            last_seen_at=_iso(moment),
        )
    )
    store.save_auth_session(
        AuthSession(
            token_hash="t3", user_id="u1", created_at=_iso(moment),
            expires_at=_iso(moment + timedelta(hours=8)),
            last_seen_at=_iso(moment),
        )
    )
    loaded = store.get_auth_session("t1")
    assert loaded.user_id == "u1" and loaded.scope == "full"
    store.touch_auth_session("t1", last_seen_at=_iso(moment + timedelta(minutes=1)))
    assert store.get_auth_session("t1").last_seen_at > loaded.last_seen_at

    assert store.prune_user_auth_sessions("u1", keep=2) == 1
    assert store.get_auth_session("t1") is None
    store.delete_auth_session("t3")
    # 空闲超时清理：last_seen 早于 cutoff。
    assert store.prune_auth_sessions(idle_minutes=30, now=_iso(moment + timedelta(hours=1))) >= 1
    assert store.get_auth_session("t2") is None


def test_documents_state_machine(store) -> None:
    doc = _doc()
    store.save_document(doc)
    assert store.get_document("d1").meta == {"k": "v"}

    updated = _doc("d1", status=ParseStatus.PARSING)
    updated.title = "文档 v2"
    assert store.update_document_if_exists(updated) is True
    assert store.get_document("d1").title == "文档 v2"
    assert store.update_document_if_exists(_doc("ghost")) is False

    # 重提让位：pending/parsing 不允许条件删除。
    assert store.delete_document_if_terminal("d1") is False
    store.update_parse_status("d1", ParseStatus.INDEXED)
    assert store.get_document("d1").parse_status == ParseStatus.INDEXED
    assert store.delete_document_if_terminal("d1") is True
    assert store.get_document("d1") is None
    assert store.delete_document_if_terminal("d1") is False

    store.save_document(_doc("d2", status=ParseStatus.FAILED))
    with pytest.raises(NotFoundError):
        store.delete_document("ghost")
    store.delete_document("d2")
    assert store.count_documents() == 0

    # version 去重查询走 find_document_by_source。
    v1 = _doc("d3")
    v2 = _doc("d3")
    v2.version = 2
    store.save_document(v1)
    store.save_document(v2)
    assert store.find_document_by_source("research", "s/d3.pdf").version == 2
    assert store.list_documents(corpus_id="research")


def test_update_parse_status_merges_error(store) -> None:
    store.save_document(_doc())
    store.update_parse_status("d1", "failed", error="解析失败", error_type="IngestError")
    doc = store.get_document("d1")
    assert doc.parse_status == ParseStatus.FAILED
    assert doc.meta["error"] == "解析失败"
    assert doc.meta["error_type"] == "IngestError"
    with pytest.raises(NotFoundError):
        store.update_parse_status("ghost", "failed", error="x")


def test_files_roundtrip(store) -> None:
    record = StoredFile(
        id="f1", sha256="a" * 64, storage_backend="local",
        storage_key="k1", original_name="x.pdf", content_type="application/pdf",
        size_bytes=10,
    )
    assert store.save_file(record) is True
    assert store.save_file(record) is False  # (sha256, backend) 去重
    assert store.get_file("f1").original_name == "x.pdf"
    assert store.get_file_by_sha("a" * 64, "local").id == "f1"
    assert store.get_file_by_sha("a" * 64, "minio") is None
    assert store.count_documents_by_file("f1") == 0

    doc = _doc()
    doc.file_id = "f1"
    store.save_document(doc)
    assert store.count_documents_by_file("f1") == 1
    store.delete_file("f1")
    assert store.get_file("f1") is None


def test_chunks_save_load_delete_and_index_stats(store) -> None:
    store.save_document(_doc())
    store.save_chunks(_chunks("d1", 3, "a"), corpus_id="research", data_level="internal")
    loaded = store.load_chunks()
    assert len(loaded) == 3
    chunk, corpus_id, data_level = loaded[0]
    assert corpus_id == "research" and data_level == "internal"
    assert chunk.text == "a 0"
    assert store.count_chunks("research") == 3

    from finrag_saturn.types import IndexStats

    store.save_index_stats(
        IndexStats(corpus_id="research", doc_count=1, chunk_count=3, phase="ready")
    )
    stats = store.index_stats("research")
    assert stats.chunk_count == 3 and stats.phase == "ready"
    assert [s.corpus_id for s in store.list_index_stats()] == ["research"]

    assert set(store.delete_chunks("d1")) == {f"d1-a-{i}" for i in range(3)}
    assert store.load_chunks() == []
    assert store.count_chunks() == 0


def test_replace_document_chunks_transactional(store) -> None:
    """T2b：单事务 delete+insert；旧 id 返回；doc_version 快照落行。"""
    store.save_document(_doc())
    store.save_chunks(_chunks("d1", 2, "old"), corpus_id="research", data_level="internal")

    removed = store.replace_document_chunks(
        "d1", _chunks("d1", 3, "new"),
        corpus_id="research", data_level="internal", doc_version=7,
    )
    assert set(removed) == {"d1-old-0", "d1-old-1"}
    rows = store.get_chunks_by_ids(["d1-new-0", "d1-new-2"])
    assert [(c.text, dv) for c, _, _, dv in rows] == [("new 0", 7), ("new 2", 7)]

    # 空 chunks 替换 = 清空该文档切片。
    removed = store.replace_document_chunks(
        "d1", [], corpus_id="research", data_level="internal", doc_version=7
    )
    assert set(removed) == {"d1-new-0", "d1-new-1", "d1-new-2"}
    assert store.count_chunks() == 0

    # 缺省 doc_version 取文档当前 version。
    store.save_chunks(_chunks("d1", 1, "v"), corpus_id="research", data_level="internal")
    removed = store.replace_document_chunks(
        "d1", _chunks("d1", 1, "v2"), corpus_id="research", data_level="internal"
    )
    assert removed == ["d1-v-0"]
    _, _, _, doc_version = store.get_chunks_by_ids(["d1-v2-0"])[0]
    assert doc_version == 1  # 文档当前 version

    with pytest.raises(NotFoundError):
        store.replace_document_chunks(
            "ghost", _chunks("ghost", 1, "x"), corpus_id="c", data_level="internal"
        )


def test_replace_document_chunks_concurrent_same_doc(store) -> None:
    """并发替换同一文档：advisory lock 串行，终态一致、无半写。"""
    store.save_document(_doc())
    results: list[list[str]] = []
    errors: list[Exception] = []

    def worker(tag: str) -> None:
        try:
            results.append(
                store.replace_document_chunks(
                    "d1", _chunks("d1", 2, tag),
                    corpus_id="research", data_level="internal",
                )
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(f"w{i}",)) for i in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    # 终态：仅剩最后完成者的 2 片（每次替换先清空旧片）。
    assert store.count_chunks() == 2


def test_sessions_and_messages(store) -> None:
    store.save_user(User(id="u1", username="alice"))
    session_id = store.create("u1", title="t")
    store.append_message(
        session_id, ChatMessage(role="user", content="你好")
    )
    store.append_message(
        session_id,
        ChatMessage(
            role="assistant", content="回答",
            citations=[Citation(doc_id="d1", title="文档", page=1, snippet="s")],
            refused=True, latency_ms=12.5,
        ),
    )
    history = store.history(session_id)
    assert [m.role for m in history] == ["user", "assistant"]
    assert history[0].content == "你好"
    assert history[1].citations[0].doc_id == "d1"
    assert history[1].refused and history[1].latency_ms == 12.5

    assert store.get_session(session_id).user_id == "u1"
    assert store.list_sessions("u1")[0].id == session_id
    with pytest.raises(NotFoundError):
        store.append_message("ghost", ChatMessage(role="user", content="x"))

    store.delete(session_id)
    assert store.get_session(session_id) is None
    assert store.history(session_id) == []


def test_grants(store) -> None:
    grant = PermissionGrant(
        subject="analyst", subject_type="role", corpus_id="*", data_level=DataLevel.PUBLIC
    )
    assert store.save_grant(grant) is True
    assert store.save_grant(grant) is False  # 幂等
    store.add_grant(
        PermissionGrant(subject="risk", subject_type="dept", corpus_id="research")
    )
    grants = store.list_grants()
    assert len(grants) == 2
    assert {g.subject for g in grants} == {"analyst", "risk"}


def test_audit_chain_write_verify_and_query(store) -> None:
    for n in range(5):
        store.log(_event(n))
    assert store.verify_audit_chain() is True
    ok, message = store.audit_chain_status()
    assert ok and "5 条" in message

    # 检索过滤。
    assert len(store.query(limit=10)) == 5
    assert len(store.query(user_id="u1", action="QUERY")) == 5
    assert store.query(action="NOPE") == []

    # 链头锚点与末条一致。
    import psycopg

    with psycopg.connect(PG_DSN) as conn:
        head = conn.execute(
            "SELECT last_seq, last_hash FROM audit_chain_head WHERE id = 1"
        ).fetchone()
        last = conn.execute(
            "SELECT seq, hash FROM audit_events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
    assert (head[0], head[1]) == (last[0], last[1])


def test_audit_chain_detects_tampering(store) -> None:
    for n in range(3):
        store.log(_event(n))
    assert store.verify_audit_chain() is True

    import psycopg

    # 尾部截断检测：删末条 → 剩余行哈希仍完整，链头锚点不一致先暴露。
    with psycopg.connect(PG_DSN) as conn:
        conn.execute("DELETE FROM audit_events WHERE seq = 3")
    ok, message = store.audit_chain_status()
    assert ok is False and "链头锚点不一致" in message

    # 篡改检测：改行内容 → 逐行哈希校验先于锚点检查返回（对等 SqliteStore 顺序）。
    with psycopg.connect(PG_DSN) as conn:
        conn.execute(
            "UPDATE audit_events SET detail = '{\"x\": 1}' WHERE seq = 1"
        )
    ok, message = store.audit_chain_status()
    assert ok is False and "哈希不匹配" in message


def test_audit_chain_concurrent_writes_no_fork(store) -> None:
    """多线程并发 log：advisory xact lock 串行链尾，链不分叉。"""
    total, per_thread = 8, 25
    errors: list[Exception] = []

    def worker(tag: int) -> None:
        # id 是主键（对等 SQLite schema）：并发写入必须用唯一 id。
        for i in range(per_thread):
            try:
                store.log(
                    AuditEvent(
                        id=f"w{tag}-{i}", ts=_now(), user_id="u1",
                        action="QUERY", resource="r", detail={"tag": tag, "i": i},
                    )
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(tag,)) for tag in range(total)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors

    ok, message = store.audit_chain_status()
    assert ok, message
    assert f"{total * per_thread} 条" in message

    import psycopg

    with psycopg.connect(PG_DSN) as conn:
        seqs = [r[0] for r in conn.execute("SELECT seq FROM audit_events ORDER BY seq")]
        assert seqs == list(range(1, total * per_thread + 1))  # 显式 seq 单调无洞


def test_audit_prune(store) -> None:
    import psycopg

    for n in range(2):
        store.log(_event(n))
    with psycopg.connect(PG_DSN) as conn:
        conn.execute("UPDATE audit_events SET ts = '2020-01-01T00:00:00+00:00'")
    assert store.prune_audit(180) == 2
    assert store.query(limit=10) == []


def test_fail_closed_on_unreachable_dsn() -> None:
    """fail-closed：连接失败抛 ProviderError，绝不静默降级。"""
    bad = "postgresql://finrag:nopass@127.0.0.1:1/nowhere"
    with pytest.raises(ProviderError):
        PgStore(bad, pool_min=1, pool_max=1, open_timeout=2.0)


def test_redact_dsn() -> None:
    assert redact_dsn("postgresql://u:secret@127.0.0.1:5432/db") == (
        "postgresql://u@127.0.0.1:5432/db"
    )
    assert redact_dsn("postgresql://u@h/db") == "postgresql://u@h/db"


def test_missing_schema_fails_closed(_schema) -> None:
    """缺表时初始化报错并指引用 alembic（在独立 schema-less 库不可行，
    此处以手工 DROP 单表模拟 alembic 未执行的场景）。"""
    import psycopg

    dsn = PG_DSN
    pg = PgStore(dsn, pool_min=1, pool_max=2)
    with psycopg.connect(dsn) as conn:
        conn.execute("DROP TABLE IF EXISTS chunks_tmp_probe")
        # 模拟：临时移除一张基线表后重新构造应报错。
        conn.execute("ALTER TABLE chunks RENAME TO chunks_tmp_probe")
    try:
        with pytest.raises(ProviderError) as excinfo:
            PgStore(dsn, pool_min=1, pool_max=2)
        assert "alembic upgrade head" in str(excinfo.value)
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute("ALTER TABLE chunks_tmp_probe RENAME TO chunks")
    pg.close()


# ---------------------------------------------------------------------------
# 3a t3t0002：users.totp_secret 应用层 AES-256-GCM 加密迁移。
# 覆盖：新旧混合两行（明文加密、密文跳过）、重放幂等、缺钥 fail-closed。
# ---------------------------------------------------------------------------
def _alembic_cfg():
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(_REPO, "alembic"))
    return cfg


def _set_totp_secret(user_id: str, value: str) -> None:
    import psycopg

    with psycopg.connect(PG_DSN) as conn:
        conn.execute(
            "UPDATE users SET totp_secret = %s WHERE id = %s", (value, user_id)
        )


def _all_totp_secrets() -> dict[str, str]:
    import psycopg

    with psycopg.connect(PG_DSN) as conn:
        rows = conn.execute("SELECT id, totp_secret FROM users").fetchall()
    return dict(rows)


def test_t3t0002_encrypts_plaintext_rows_idempotently(
    _schema, store, monkeypatch
) -> None:
    """明文行 → enc:v1: 密文；已加密行原值未触碰；重放逐字节幂等。"""
    from alembic import command

    from finrag_saturn.core.security.secret_box import (
        SecretBox,
        load_key,
        looks_encrypted,
    )

    box = SecretBox(load_key(TEST_TOTP_ENC_KEY))
    legacy_plain = "JBSWY3DPEHPK3PXP"  # 旧明文行（迁移前形态）
    modern_cipher = box.seal("MFRGGZDFMZTWQ2LK")  # 迁移前已加密行
    store.save_user(User(id="u-legacy", username="legacy", role="sysadmin"))
    store.save_user(User(id="u-modern", username="modern", role="sysadmin"))
    _set_totp_secret("u-legacy", legacy_plain)
    _set_totp_secret("u-modern", modern_cipher)

    cfg = _alembic_cfg()
    monkeypatch.setenv("FINRAG_TOTP_ENC_KEY", TEST_TOTP_ENC_KEY)
    # 版本表退回 t3t0001 再升级 → 实际执行 t3t0002（不触发 downgrade）。
    command.stamp(cfg, "t3t0001")
    command.upgrade(cfg, "head")

    rows = _all_totp_secrets()
    assert looks_encrypted(rows["u-legacy"])
    assert box.unseal(rows["u-legacy"]) == legacy_plain
    assert rows["u-modern"] == modern_cipher  # NOT LIKE 'enc:v1:%' 跳过

    # 幂等重放：两行均已带前缀，再跑一遍值逐字节不变。
    command.stamp(cfg, "t3t0001")
    command.upgrade(cfg, "head")
    assert _all_totp_secrets() == rows


def test_t3t0002_aborts_without_enc_key(
    _schema, store, monkeypatch, tmp_path
) -> None:
    """缺钥 fail-closed：中止迁移并给出明确错误，明文行无半迁移态。"""
    from alembic import command

    plain = "JBSWY3DPEHPK3PXP"
    store.save_user(User(id="u-plain", username="plain", role="sysadmin"))
    _set_totp_secret("u-plain", plain)

    cfg = _alembic_cfg()
    monkeypatch.delenv("FINRAG_TOTP_ENC_KEY", raising=False)
    # cwd 指向无 .env 的临时目录：_load_enc_key 的 .env 兜底也为空。
    monkeypatch.chdir(tmp_path)
    command.stamp(cfg, "t3t0001")
    try:
        with pytest.raises(SystemExit, match="FINRAG_TOTP_ENC_KEY"):
            command.upgrade(cfg, "head")
    finally:
        command.stamp(cfg, "head")  # 还原版本表，不影响后续用例
    # 事务回滚：明文行保持明文，未出现半迁移态。
    assert _all_totp_secrets()["u-plain"] == plain
