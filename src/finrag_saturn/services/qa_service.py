"""问答用例（一期核心：问答 + 文档回复）。"""
from __future__ import annotations

from collections.abc import Iterator

from finrag_saturn.core.generation.streaming import StreamEvent
from finrag_saturn.core.pipeline import QAPipeline
from finrag_saturn.observability import monitor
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
        with monitor.span(
            "qa.ask",
            session=session_id is not None,
            question_chars=len(question or ""),
        ):
            return self.pipeline.ask(
                question,
                user,
                session_id=session_id,
                persist_question=persist_question,
            )

    def ask_stream(
        self, question: str, user: User, *, session_id: str | None = None
    ) -> Iterator[StreamEvent]:
        """流式问答（T0-5）：delta* → refusal | done | error 事件序列。

        生成器函数：``qa.ask`` span 需要跨事件消费存活（yield from 而非
        return），否则 with 块会在底层生成器启动前就结束。
        """
        with monitor.span(
            "qa.ask",
            stream=True,
            session=session_id is not None,
            question_chars=len(question or ""),
        ):
            yield from self.pipeline.ask_stream(question, user, session_id=session_id)
