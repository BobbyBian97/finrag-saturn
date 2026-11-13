"""问答用例（一期核心：问答 + 文档回复）。"""
from __future__ import annotations

from finrag_saturn.core.pipeline import QAPipeline
from finrag_saturn.observability import monitor
from finrag_saturn.types import Answer, User


class QAService:
    def __init__(self, pipeline: QAPipeline) -> None:
        self.pipeline = pipeline

    def ask(self, question: str, user: User, *, session_id: str | None = None) -> Answer:
        """单轮/会话内问答（含引用与拒答）。"""
        with monitor.span(
            "qa.ask",
            session=session_id is not None,
            question_chars=len(question or ""),
        ):
            return self.pipeline.ask(question, user, session_id=session_id)
