"""SQLite 存储适配器（F-03/07/09/11）：元数据、会话、审计、索引状态。WAL 模式。

NF-02：并发或写入争用超限时，按同 Protocol 切换 PostgreSQL 适配器。
"""
from __future__ import annotations

from finrag_saturn.types import AuditEvent, ChatMessage, Document, IndexStats


class SqliteStore:
    """SessionStore / AuditLogger / 文档元数据接口的 SQLite 实现。M1/M3 实现。"""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path

    # ---- 文档元数据（F-09）----
    def save_document(self, doc: Document) -> None:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    def get_document(self, document_id: str) -> Document | None:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    def list_documents(self, *, corpus_id: str | None = None) -> list[Document]:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    def delete_document(self, document_id: str) -> None:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    def update_parse_status(self, document_id: str, status: str) -> None:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    # ---- 索引状态（F-03）----
    def save_index_stats(self, stats: IndexStats) -> None:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    def index_stats(self, corpus_id: str) -> IndexStats | None:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    # ---- 会话（F-07）----
    def create(self, user_id: str, *, title: str = "") -> str:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")

    def append_message(self, session_id: str, message: ChatMessage) -> None:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")

    def history(self, session_id: str) -> list[ChatMessage]:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")

    # ---- 审计（F-11）----
    def log(self, event: AuditEvent) -> None:
        raise NotImplementedError("M3 治理补全实现（FRS-RA-003 第 13 章）")

    def query(
        self,
        *,
        user_id: str | None = None,
        action: str | None = None,
        since: str | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        raise NotImplementedError("M3 治理补全实现（FRS-RA-003 第 13 章）")
