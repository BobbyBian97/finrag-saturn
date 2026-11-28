"""问答主链路（F-04~F-08）：权限注入、拒答、会话历史与审计。"""
from __future__ import annotations

import pytest

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.exceptions import NotFoundError
from finrag_saturn.core.generation.answer import GroundedGenerator
from finrag_saturn.core.pipeline import QAPipeline
from finrag_saturn.core.retrieval.rerank import RerankStage
from finrag_saturn.core.security.authz import RoleBasedAuthorizer
from finrag_saturn.types import Answer, Chunk, DataLevel, RetrievalHit, User


class FakeChat:
    def __init__(self, reply: str = "营业收入为12.5亿元[1]。") -> None:
        self.reply = reply
        self.calls: list[list] = []

    def chat(self, messages, *, stream: bool = False):
        self.calls.append(list(messages))
        return self.reply


class FakeRetriever:
    def __init__(self, hits: list[RetrievalHit]) -> None:
        self.hits = hits
        self.last_access = None

    def retrieve(self, query, *, top_k, access):
        self.last_access = access
        return self.hits[:top_k]


class FakeGenerator:
    def __init__(self) -> None:
        self.seen_history: list = []

    def generate(self, question, hits, history=None) -> Answer:
        self.seen_history.append(list(history or []))
        return Answer(content=f"答复：{question}", latency_ms=1.0)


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


def test_pipeline_qa_with_audit(store) -> None:
    chat = FakeChat()
    retriever = FakeRetriever(_hits())
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=retriever,
        generator=GroundedGenerator(chat=chat),
        reranker=RerankStage(),
        audit_logger=store,
        session_store=store,
        top_k=2,
        candidate_k=30,
    )
    answer = pipeline.ask("营业收入是多少？", _admin())

    assert answer.refused is False
    assert "[1]" in answer.content
    assert answer.latency_ms is not None
    assert retriever.last_access.allowed_corpuses == frozenset({"*"})
    assert retriever.last_access.allowed_levels == frozenset(DataLevel)
    prompt = chat.calls[0][-1].content
    assert "[1] 营业收入12.5亿元" in prompt and "[2] 营业收入12.5亿元" in prompt
    # 精排截断到 top_k=2（提示词内只应出现两条资料）
    assert "[3]" not in prompt

    actions = [event.action for event in store.query(limit=20)]
    assert "QUERY" in actions and "ANSWER" in actions


def test_query_audit_stores_hash_not_question_text(store) -> None:
    """审计不落问题正文（README 承诺），只留可对账的哈希与长度。"""
    import hashlib

    question = "客户张三的持仓风险如何？"
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever([]),
        generator=GroundedGenerator(chat=FakeChat()),
        audit_logger=store,
    )
    pipeline.ask(question, _admin())
    event = store.query(action="QUERY", limit=10)[0]
    assert "question" not in event.detail
    assert event.detail["question_chars"] == len(question)
    assert event.detail["question_sha256"] == hashlib.sha256(
        question.encode("utf-8")
    ).hexdigest()


def test_pipeline_ask_error_is_audited(store) -> None:
    """非流式生成异常也必须留 ANSWER(outcome=error)，与流式一致。"""

    class BoomGenerator:
        def generate(self, question, hits, history=None):
            raise RuntimeError("provider down")

    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=BoomGenerator(),
        audit_logger=store,
    )
    with pytest.raises(RuntimeError, match="provider down"):
        pipeline.ask("营业收入？", _admin())
    answers = store.query(action="ANSWER", limit=10)
    assert answers and answers[-1].outcome == "error"


def test_pipeline_refusal_audited(store) -> None:
    chat = FakeChat()
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever([]),
        generator=GroundedGenerator(chat=chat),
        audit_logger=store,
    )
    answer = pipeline.ask("不存在的问题", _admin())
    assert answer.refused is True
    assert chat.calls == []
    assert "REFUSAL" in [event.action for event in store.query(limit=10)]


def test_pipeline_session_history_injection(store) -> None:
    generator = FakeGenerator()
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=generator,
        session_store=store,
    )
    session_id = store.create("admin", title="测试会话")

    pipeline.ask("第一个问题", _admin(), session_id=session_id)
    pipeline.ask("第二个问题", _admin(), session_id=session_id)

    first_history, second_history = generator.seen_history
    assert first_history == []
    assert [message.content for message in second_history] == ["第一个问题", "答复：第一个问题"]

    messages = store.history(session_id)
    assert [message.role for message in messages] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]


def test_pipeline_persists_question_when_generation_fails(store) -> None:
    class FailingGenerator:
        def generate(self, question, hits, history=None) -> Answer:
            raise RuntimeError("provider timed out")

    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever(_hits()),
        generator=FailingGenerator(),
        session_store=store,
    )
    session_id = store.create("admin", title="失败会话")

    with pytest.raises(RuntimeError):
        pipeline.ask("问题要保留", _admin(), session_id=session_id)

    messages = store.history(session_id)
    assert [message.role for message in messages] == ["user"]
    assert messages[0].content == "问题要保留"


def test_pipeline_unknown_session_raises(store) -> None:
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=FakeRetriever([]),
        generator=FakeGenerator(),
        session_store=store,
    )
    with pytest.raises(NotFoundError):
        pipeline.ask("q", _admin(), session_id="missing")
