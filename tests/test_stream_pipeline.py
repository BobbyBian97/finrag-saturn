"""QAPipeline.ask_stream（T0-5）：审计、会话落库、降级与异常转 error。"""
from __future__ import annotations

import pytest

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.generation.answer import GroundedGenerator
from finrag_saturn.core.generation.streaming import (
    EVT_DELTA,
    EVT_DONE,
    EVT_ERROR,
    EVT_REFUSAL,
    StreamEvent,
)
from finrag_saturn.core.pipeline import QAPipeline
from finrag_saturn.core.retrieval.rerank import RerankStage
from finrag_saturn.core.security.authz import RoleBasedAuthorizer
from finrag_saturn.services.qa_service import QAService
from finrag_saturn.types import Answer, Chunk, RetrievalHit, User


class StreamChat:
    """按分片流式输出的 ChatProvider 替身。"""

    def __init__(self, pieces: list[str]) -> None:
        self.pieces = pieces
        self.calls: list[list] = []

    def chat(self, messages, *, stream: bool = False):
        self.calls.append(list(messages))
        yield from self.pieces


class PlainGenerator:
    """仅实现非流式 generate 的 Generator（protocols 最小集）：验证降级路径。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def generate(self, question, hits, history=None) -> Answer:
        self.calls.append((question, list(hits), list(history or [])))
        return Answer(content=f"答复：{question}", latency_ms=1.0)


class FailingStreamChat:
    def chat(self, messages, *, stream: bool = False):
        raise ProviderError("Chat 流式调用失败：connection closed")

    def generate(self, question, hits, history=None) -> Answer:  # pragma: no cover
        raise AssertionError("不应被调用")


class FakeRetriever:
    def __init__(self, hits: list[RetrievalHit]) -> None:
        self.hits = hits

    def retrieve(self, query, *, top_k, access):
        return self.hits[:top_k]


def _hits() -> list[RetrievalHit]:
    return [
        RetrievalHit(
            chunk=Chunk(
                id=f"d1-{i:04d}",
                doc_id="d1",
                seq=i,
                text="营业收入12.5亿元",
                anchor={"title": "三季报"},
            ),
            score=1.0 - i * 0.1,
        )
        for i in range(3)
    ]


def _admin() -> User:
    return User(id="admin", username="admin", role="sysadmin")


@pytest.fixture()
def store(tmp_path) -> SqliteStore:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    yield store
    store.close()


def _events(pipeline: QAPipeline, question: str, *, session_id=None) -> list:
    return list(pipeline.ask_stream(question, _admin(), session_id=session_id))


def test_ask_stream_deltas_then_done_with_audit_and_session(store) -> None:
    chat = StreamChat(["营业收入为12.5亿元[1]。", "净利润为3.2亿元[2]。"])
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=GroundedGenerator(chat=chat),
        reranker=RerankStage(),
        audit_logger=store,
        session_store=store,
        top_k=2,
        candidate_k=30,
    )
    session_id = store.create("admin", title="流式会话")

    events = _events(pipeline, "营业收入是多少？", session_id=session_id)

    kinds = [e.kind for e in events]
    assert kinds[0] == EVT_DELTA
    assert kinds[-1] == EVT_DONE
    assert set(kinds) <= {EVT_DELTA, EVT_DONE}
    answer = events[-1].answer
    assert answer is not None and answer.refused is False
    assert "[1]" in answer.content
    # 终止事件延迟为全链路口径（含检索），且已落会话。
    assert answer.latency_ms is not None
    messages = store.history(session_id)
    assert [m.role for m in messages] == ["user", "assistant"]
    assert messages[1].content == answer.content
    assert messages[1].citations == answer.citations

    actions = [event.action for event in store.query(limit=20)]
    assert "QUERY" in actions and "ANSWER" in actions


def test_ask_stream_refusal_records_refusal_audit(store) -> None:
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever([]),
        generator=GroundedGenerator(chat=StreamChat(["x"])),
        audit_logger=store,
        session_store=store,
    )
    events = _events(pipeline, "不存在的问题", session_id=None)
    assert [e.kind for e in events] == [EVT_REFUSAL]
    answer = events[0].answer
    assert answer is not None and answer.refused is True
    assert "REFUSAL" in [event.action for event in store.query(limit=10)]


def test_ask_stream_generator_error_becomes_error_event(store) -> None:
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=GroundedGenerator(chat=FailingStreamChat()),
        audit_logger=store,
    )
    events = _events(pipeline, "问题", session_id=None)
    # ProviderError 属业务异常：对外文案透传、不含堆栈。
    assert [e.kind for e in events] == [EVT_ERROR]
    assert "流式调用失败" in events[0].message and "Traceback" not in events[0].message

    audit_events = store.query(limit=10)
    error_records = [
        event
        for event in audit_events
        if event.action == "ANSWER" and event.outcome == "error"
    ]
    assert error_records, "异常路径同样要审计"
    assert "ProviderError" in error_records[0].detail["error"]


def test_ask_stream_unexpected_error_hides_details(store) -> None:
    class ExplodingGenerator:
        def generate_stream(self, question, hits, history=None):
            yield StreamEvent(kind=EVT_DELTA, text="半截")
            raise RuntimeError("internal secret")

    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=ExplodingGenerator(),
        audit_logger=store,
    )
    events = _events(pipeline, "问题", session_id=None)
    kinds = [e.kind for e in events]
    assert kinds[0] == EVT_DELTA and kinds[-1] == EVT_ERROR
    assert "internal secret" not in events[-1].message
    assert events[-1].message == "服务内部错误，请稍后重试"


def test_ask_stream_unknown_session_becomes_error_event(store) -> None:
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=PlainGenerator(),
        audit_logger=store,
        session_store=store,
    )
    events = _events(pipeline, "q", session_id="missing")
    assert [e.kind for e in events] == [EVT_ERROR]
    assert "会话不存在" in events[0].message
    # QUERY 先行审计；会话缺失按异常路径落 ANSWER(outcome=error)。
    records = store.query(limit=10)
    by_action = {event.action: event for event in records}
    assert set(by_action) == {"QUERY", "ANSWER"}
    assert by_action["ANSWER"].outcome == "error"
    assert "NotFoundError" in by_action["ANSWER"].detail["error"]


def test_ask_stream_plain_generator_degrades_to_single_shot(store) -> None:
    generator = PlainGenerator()
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=generator,
        audit_logger=store,
        session_store=store,
    )
    session_id = store.create("admin")
    events = _events(pipeline, "第一问", session_id=session_id)
    kinds = [e.kind for e in events]
    assert kinds == [EVT_DELTA, EVT_DONE]
    assert events[0].text == "答复：第一问"

    # 降级路径同样有会话历史（第二问可见第一问答复）。
    _events(pipeline, "第二问", session_id=session_id)
    question, hits, history = generator.calls[-1]
    assert [m.content for m in history][-1] == "答复：第一问"
    messages = store.history(session_id)
    assert [m.role for m in messages] == ["user", "assistant", "user", "assistant"]


def test_qa_service_exposes_ask_stream(store) -> None:
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=GroundedGenerator(chat=StreamChat(["营业收入为12.5亿元[1]。"])),
        audit_logger=store,
    )
    service = QAService(pipeline)
    events = list(service.ask_stream("q", _admin(), session_id=None))
    assert events[-1].kind == EVT_DONE


def test_ask_stream_history_injected_to_generator(store) -> None:
    class RecordingStreamGenerator:
        def __init__(self) -> None:
            self.seen_history: list[list] = []

        def generate_stream(self, question, hits, history=None):
            self.seen_history.append(list(history or []))
            yield StreamEvent(kind=EVT_DONE, answer=Answer(content="ok"))

    generator = RecordingStreamGenerator()
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=generator,
        session_store=store,
    )
    session_id = store.create("admin")
    _events(pipeline, "第一问", session_id=session_id)
    _events(pipeline, "第二问", session_id=session_id)
    assert generator.seen_history[0] == []
    assert [m.content for m in generator.seen_history[1]] == ["第一问", "ok"]


def test_ask_stream_missing_terminal_becomes_error() -> None:
    class NoTerminalGenerator:
        def generate_stream(self, question, hits, history=None):
            from finrag_saturn.core.generation.streaming import StreamEvent

            yield StreamEvent(kind=EVT_DELTA, text="只有增量没有终止")

    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=NoTerminalGenerator(),
    )
    events = _events(pipeline, "q", session_id=None)
    assert [e.kind for e in events][-1] == EVT_ERROR
    assert "未返回" in events[-1].message


def test_ask_persist_question_false_keeps_single_assistant_message(store) -> None:
    """流式降级重放：persist_question=False 不重复落用户问题。"""
    chat = StreamChat(["营业收入为12.5亿元[1]。"])
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=GroundedGenerator(chat=chat),
        reranker=RerankStage(),
        audit_logger=store,
        session_store=store,
        top_k=2,
        candidate_k=30,
    )
    session_id = store.create("admin", title="降级重放")
    answer = pipeline.ask(
        "营业收入是多少？", _admin(), session_id=session_id, persist_question=False
    )
    messages = store.history(session_id)
    assert [m.role for m in messages] == ["assistant"]
    assert messages[0].content == answer.content
