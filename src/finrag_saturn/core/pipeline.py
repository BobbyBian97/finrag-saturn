"""问答主链路编排（FRS-RA-003 5.2）。

QAService.ask → Authorizer → Retriever → [Reranker] → Generator(拒答+引用)
→ SessionStore → AuditLogger。
"""
from __future__ import annotations

import time

from finrag_saturn.core.exceptions import NotFoundError
from finrag_saturn.core.protocols import (
    AuditLogger,
    Authorizer,
    Generator,
    Reranker,
    Retriever,
    SessionStore,
)
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.observability import monitor
from finrag_saturn.types import Answer, ChatMessage, User


class QAPipeline:
    """问答链路编排器（一期核心）。"""

    def __init__(
        self,
        *,
        authorizer: Authorizer,
        retriever: Retriever,
        generator: Generator,
        reranker: Reranker | None = None,
        audit_logger: AuditLogger | None = None,
        session_store: SessionStore | None = None,
        top_k: int = 5,
        candidate_k: int = 30,
        max_history_messages: int = 10,
    ) -> None:
        self.authorizer = authorizer
        self.retriever = retriever
        self.generator = generator
        self.reranker = reranker
        self.audit_logger = audit_logger
        self.session_store = session_store
        self.top_k = top_k
        self.candidate_k = candidate_k
        self.max_history_messages = max_history_messages

    def ask(self, question: str, user: User, *, session_id: str | None = None) -> Answer:
        """执行完整问答链路（含拒答与审计；拒答同样入审计）。"""
        started = time.perf_counter()
        audit = AuditService(self.audit_logger) if self.audit_logger is not None else None

        if audit is not None:
            audit.record(
                user_id=user.id,
                action=AuditAction.QUERY,
                resource="qa",
                detail={"question": question, "session_id": session_id},
            )

        history: list[ChatMessage] = []
        if session_id is not None:
            with monitor.span("qa.history", session_id=session_id):
                if self.session_store is None:
                    raise NotFoundError("会话功能未启用")
                if self.session_store.get_session(session_id) is None:
                    raise NotFoundError(f"会话不存在：{session_id}")
                history = self.session_store.history(session_id)[
                    -self.max_history_messages :
                ]

        with monitor.span("qa.authorize", role=user.role):
            access = self.authorizer.access_filter(user)
        with monitor.span("qa.retrieve", candidate_k=self.candidate_k):
            hits = self.retriever.retrieve(
                question, top_k=self.candidate_k, access=access
            )
        with monitor.span("qa.rerank", hits=len(hits), top_k=self.top_k):
            if self.reranker is not None:
                hits = self.reranker.rerank(question, hits, top_k=self.top_k)
            else:
                hits = list(hits)[: self.top_k]

        with monitor.span("qa.generate", hits=len(hits), history=len(history)) as span:
            answer = self.generator.generate(question, hits, history)
            span.set_attributes(
                {
                    "refused": answer.refused,
                    "citations": len(answer.citations),
                    "refusal_reason": answer.refusal_reason or "",
                }
            )
        answer.latency_ms = (time.perf_counter() - started) * 1000

        if session_id is not None and self.session_store is not None:
            with monitor.span("qa.persist_session", session_id=session_id):
                self.session_store.append_message(
                    session_id, ChatMessage(role="user", content=question)
                )
                self.session_store.append_message(
                    session_id,
                    ChatMessage(
                        role="assistant",
                        content=answer.content,
                        citations=answer.citations,
                        refused=answer.refused,
                        latency_ms=answer.latency_ms,
                    ),
                )

        if audit is not None:
            audit.record(
                user_id=user.id,
                action=AuditAction.REFUSAL if answer.refused else AuditAction.ANSWER,
                resource="qa",
                detail={
                    "session_id": session_id,
                    "citation_doc_ids": [c.doc_id for c in answer.citations],
                    "refusal_reason": answer.refusal_reason,
                    "latency_ms": answer.latency_ms,
                },
            )
        monitor.metrics.inc_counter(
            "finrag_qa_outcomes_total",
            labels=(("outcome", "refused" if answer.refused else "answered"),),
        )
        return answer
