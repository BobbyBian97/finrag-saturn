"""会话用例（F-07）：会话管理与多轮上下文。"""
from __future__ import annotations

from finrag_saturn.core.exceptions import NotFoundError
from finrag_saturn.core.protocols import SessionStore
from finrag_saturn.types import ChatMessage, Session


class SessionService:
    def __init__(self, store: SessionStore) -> None:
        self.store = store

    def create(self, user_id: str, *, title: str = "") -> str:
        return self.store.create(user_id, title=title)

    def list(self, user_id: str) -> list[Session]:
        return self.store.list_sessions(user_id)

    def get(self, session_id: str) -> Session:
        session = self.store.get_session(session_id)
        if session is None:
            raise NotFoundError(f"会话不存在：{session_id}")
        return session

    def delete(self, session_id: str) -> None:
        self.get(session_id)
        self.store.delete(session_id)

    def history(self, session_id: str) -> list[ChatMessage]:
        self.get(session_id)
        return self.store.history(session_id)
