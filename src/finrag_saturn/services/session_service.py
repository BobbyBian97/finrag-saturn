"""会话用例（F-07）：会话管理与多轮上下文。M2 实现。"""
from __future__ import annotations

from finrag_saturn.core.protocols import SessionStore


class SessionService:
    def __init__(self, store: SessionStore) -> None:
        self.store = store

    def create(self, user_id: str, *, title: str = "") -> str:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")

    def delete(self, session_id: str) -> None:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")

    def history(self, session_id: str) -> list:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
