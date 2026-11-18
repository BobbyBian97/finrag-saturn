"""问答用例（一期核心：问答 + 文档回复）。"""
from __future__ import annotations

from collections.abc import Iterator

from finrag_saturn.core.generation.streaming import StreamEvent
from finrag_saturn.core.pipeline import QAPipeline
from finrag_saturn.types import Answer, User


class QAService:
    def __init__(self, pipeline: QAPipeline) -> None:
        self.pipeline = pipeline

    def ask(
        self,
        question: str,
        user: User,
        *,
        session_id: str | None = None,
        persist_question: bool = True,
    ) -> Answer:
        """单轮/会话内问答（含引用与拒答）。"""
        return self.pipeline.ask(
            question,
            user,
            session_id=session_id,
            persist_question=persist_question,
        )

    def ask_stream(
        self, question: str, user: User, *, session_id: str | None = None
    ) -> Iterator[StreamEvent]:
        """流式问答（T0-5）：delta* → refusal | done | error 事件序列。"""
        return self.pipeline.ask_stream(question, user, session_id=session_id)
