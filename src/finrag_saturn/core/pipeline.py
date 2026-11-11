"""问答主链路编排（FRS-RA-003 5.2）。

QAService.ask → Authorizer → Retriever → [Reranker] → Generator(拒答+引用)
→ SessionStore → AuditLogger。
"""
from __future__ import annotations

from finrag_saturn.core.protocols import (
    AuditLogger,
    Authorizer,
    Generator,
    Reranker,
    Retriever,
    SessionStore,
)
from finrag_saturn.types import Answer, User


class QAPipeline:
    """问答链路编排器。M2（问答纵切）里程碑实现。"""

    def __init__(
        self,
        *,
        authorizer: Authorizer,
        retriever: Retriever,
        generator: Generator,
        reranker: Reranker | None = None,
        audit_logger: AuditLogger | None = None,
        session_store: SessionStore | None = None,
    ) -> None:
        self.authorizer = authorizer
        self.retriever = retriever
        self.reranker = reranker
        self.generator = generator
        self.audit_logger = audit_logger
        self.session_store = session_store

    def ask(self, question: str, user: User, *, session_id: str | None = None) -> Answer:
        """执行完整问答链路（含拒答与审计；拒答同样入审计）。"""
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
