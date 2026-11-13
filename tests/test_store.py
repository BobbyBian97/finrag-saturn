"""SQLite 存储（F-03/07/09/10/11）：实体往返、级联与保留策略。"""
from __future__ import annotations

import pytest

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.exceptions import NotFoundError
from finrag_saturn.types import (
    AuditEvent,
    ChatMessage,
    Chunk,
    Citation,
    DataLevel,
    Document,
    ParseStatus,
    PermissionGrant,
    User,
)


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
