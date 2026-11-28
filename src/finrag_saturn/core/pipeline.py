"""问答主链路编排（FRS-RA-003 5.2）。

QAService.ask → Authorizer → Retriever → [Reranker] → Generator(拒答+引用)
→ SessionStore → AuditLogger。

ask_stream（T0-5）：同一链路的流式形态——审计 QUERY（开始）→ 检索/精排/裁剪
→ generate_stream → 终止事件落 session 消息与 ANSWER/REFUSAL 审计；任何异常
路径同样审计并在事件层转 error（不向消费方泄漏堆栈）。
"""
from __future__ import annotations

import hashlib
import time
from collections.abc import Iterator

from finrag_saturn.core.exceptions import FinragError, NotFoundError
from finrag_saturn.core.generation.budget import fit_hits
from finrag_saturn.core.generation.streaming import (
    EVT_DELTA,
    EVT_DONE,
    EVT_ERROR,
    EVT_REFUSAL,
    StreamEvent,
)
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
from finrag_saturn.types import Answer, ChatMessage, RetrievalHit, User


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
        max_context_chars: int | None = None,
        context_prefix_enabled: bool = True,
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
        self.max_context_chars = max_context_chars
        self.context_prefix_enabled = context_prefix_enabled

    def _prepare(
        self,
        question: str,
        user: User,
        *,
        session_id: str | None,
        persist_user_question: bool = True,
    ) -> tuple[list[ChatMessage], list[RetrievalHit]]:
        """ask/ask_stream 共用前置：会话校验与历史 → 先落用户问题 → 检索/精排/裁剪。"""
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

        if (
            persist_user_question
            and session_id is not None
            and self.session_store is not None
        ):
            # 先落用户问题：即使检索/生成失败，刷新后问题仍然保留。
            self.session_store.append_message(
                session_id, ChatMessage(role="user", content=question)
            )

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

        # P0-5：生成前按 max_context_chars 裁剪；裁剪后的 hits 同时供生成与
        # CitationBuilder 使用，保持 [n] 一一对应。
        hits = fit_hits(
            hits,
            max_chars=self.max_context_chars,
            prefix_enabled=self.context_prefix_enabled,
        )
        return history, list(hits)

    def _query_audit(
        self,
        audit: AuditService | None,
        question: str,
        user: User,
        session_id: str | None,
    ) -> None:
        if audit is not None:
            # 不落问题正文（README 隐私承诺）：只保留可对账的哈希与长度。
            audit.record(
                user_id=user.id,
                action=AuditAction.QUERY,
                resource="qa",
                detail={
                    "question_sha256": hashlib.sha256(
                        question.encode("utf-8")
                    ).hexdigest(),
                    "question_chars": len(question),
                    "session_id": session_id,
                },
            )

    def _generate_and_persist(
        self,
        question: str,
        hits: list[RetrievalHit],
        history: list[ChatMessage],
        answer: Answer,
        *,
        session_id: str | None,
    ) -> None:
        """ask/ask_stream 共用后段：指标计数 + 会话落库（含 span 观测）。"""
        monitor.metrics.inc_counter(
            "finrag_qa_outcomes_total",
            labels=(("outcome", "refused" if answer.refused else "answered"),),
        )
        # 引用条数直方图：Grafana 面板用 sum/count 得平均引用数。
        monitor.metrics.observe("finrag_qa_citations", float(len(answer.citations)))
        if session_id is not None and self.session_store is not None:
            with monitor.span("qa.persist_session", session_id=session_id):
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

    def ask(
        self,
        question: str,
        user: User,
        *,
        session_id: str | None = None,
        persist_question: bool = True,
    ) -> Answer:
        """执行完整问答链路（含拒答与审计；拒答同样入审计）。

        ``persist_question=False`` 供流式降级重放使用：SSE 侧已先落用户
        问题后连接中断时，非流式回退不得把同一问题二次落库。
        """
        started = time.perf_counter()
        audit = AuditService(self.audit_logger) if self.audit_logger is not None else None
        self._query_audit(audit, question, user, session_id)

        try:
            history, hits = self._prepare(
                question,
                user,
                session_id=session_id,
                persist_user_question=persist_question,
            )
            with monitor.span(
                "qa.generate", hits=len(hits), history=len(history)
            ) as span:
                answer = self.generator.generate(question, hits, history)
                span.set_attributes(
                    {
                        "refused": answer.refused,
                        "citations": len(answer.citations),
                        "refusal_reason": answer.refusal_reason or "",
                    }
                )
            answer.latency_ms = (time.perf_counter() - started) * 1000
            self._generate_and_persist(
                question, hits, history, answer, session_id=session_id
            )
        except Exception as exc:
            # 与流式一致：生成/持久化失败同样留 ANSWER(outcome=error)。
            if audit is not None:
                audit.record(
                    user_id=user.id,
                    action=AuditAction.ANSWER,
                    resource="qa",
                    detail={
                        "session_id": session_id,
                        "error": f"{type(exc).__name__}: {exc}",
                        "latency_ms": (time.perf_counter() - started) * 1000,
                    },
                    outcome="error",
                )
            raise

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
        return answer

    def ask_stream(
        self, question: str, user: User, *, session_id: str | None = None
    ) -> Iterator[StreamEvent]:
        """流式问答链路（T0-5）：delta* → refusal | done；异常转 error 事件。

        终止事件（refusal/done）在产出给消费方之前先完成 session 落库与
        ANSWER/REFUSAL 审计，客户端中途断开不影响留痕。
        """
        started = time.perf_counter()
        audit = AuditService(self.audit_logger) if self.audit_logger is not None else None
        self._query_audit(audit, question, user, session_id)

        terminal: StreamEvent | None = None
        try:
            history, hits = self._prepare(question, user, session_id=session_id)
            with monitor.span(
                "qa.generate", hits=len(hits), history=len(history), stream=True
            ):
                generate_stream = getattr(self.generator, "generate_stream", None)
                if generate_stream is None:
                    # Generator 仅实现非流式契约（protocols.Generator 最小集）：
                    # 降级为一次性 delta + 终止事件，链路语义不变。
                    events: Iterator[StreamEvent] = self._single_shot_events(
                        question, hits, history
                    )
                else:
                    events = generate_stream(question, hits, history)
                for event in events:
                    if event.kind == EVT_DELTA:
                        yield event
                    else:
                        terminal = event
        except Exception as exc:
            # 异常路径同样审计；对外事件不泄漏内部细节与堆栈。
            if audit is not None:
                audit.record(
                    user_id=user.id,
                    action=AuditAction.ANSWER,
                    resource="qa",
                    detail={
                        "session_id": session_id,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    outcome="error",
                )
            yield StreamEvent(kind=EVT_ERROR, message=self._client_message(exc))
            return

        if terminal is None or terminal.answer is None:
            if audit is not None:
                audit.record(
                    user_id=user.id,
                    action=AuditAction.ANSWER,
                    resource="qa",
                    detail={"session_id": session_id, "error": "生成器未返回终止事件"},
                    outcome="error",
                )
            yield StreamEvent(kind=EVT_ERROR, message="生成器未返回结果")
            return

        answer = terminal.answer
        answer.latency_ms = (time.perf_counter() - started) * 1000
        self._generate_and_persist(question, hits, history, answer, session_id=session_id)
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
        yield terminal

    def _single_shot_events(
        self, question: str, hits: list[RetrievalHit], history: list[ChatMessage]
    ) -> Iterator[StreamEvent]:
        """无 generate_stream 的 Generator 降级路径：完整生成后一次性产出。"""
        answer = self.generator.generate(question, hits, history)
        if answer.content and not answer.refused:
            yield StreamEvent(kind=EVT_DELTA, text=answer.content)
        yield StreamEvent(
            kind=EVT_REFUSAL if answer.refused else EVT_DONE, answer=answer
        )

    @staticmethod
    def _client_message(exc: Exception) -> str:
        """SSE 对外错误消息：业务异常透传文案，其余异常隐藏内部细节。"""
        if isinstance(exc, FinragError):
            return str(exc)
        return "服务内部错误，请稍后重试"
