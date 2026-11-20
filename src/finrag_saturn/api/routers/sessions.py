"""会话路由（F-07）：创建/列表/删除与追问。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from finrag_saturn.api.deps import ensure_session_owner, get_container, get_current_user
from finrag_saturn.api.schemas import (
    AskRequest,
    AskResponse,
    MessageOut,
    SessionCreate,
    SessionOut,
    to_ask_response,
)
from finrag_saturn.bootstrap import Container
from finrag_saturn.types import Session, User

router = APIRouter(prefix="/api/v1/qa/sessions", tags=["sessions"])


def _ensure_owner(container: Container, session_id: str, user: User) -> Session:
    """归属校验 + 取回会话（不存在的 404 由 ``container.sessions.get`` 抛出）。"""
    ensure_session_owner(container, session_id, user)
    return container.sessions.get(session_id)


@router.post("", response_model=SessionOut)
def create_session(
    payload: SessionCreate,
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SessionOut:
    session_id = container.sessions.create(user.id, title=payload.title)
    return SessionOut.model_validate(container.sessions.get(session_id))


@router.get("", response_model=list[SessionOut])
def list_sessions(
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> list[SessionOut]:
    return [
        SessionOut.model_validate(s) for s in container.sessions.list(user.id)
    ]


@router.get("/{session_id}/messages", response_model=list[MessageOut])
def list_messages(
    session_id: str,
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> list[MessageOut]:
    """会话历史（F-07）。"""
    _ensure_owner(container, session_id, user)
    return [
        MessageOut.model_validate(message)
        for message in container.sessions.history(session_id)
    ]


@router.delete("/{session_id}")
def delete_session(
    session_id: str,
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> dict[str, bool]:
    _ensure_owner(container, session_id, user)
    container.sessions.delete(session_id)
    return {"deleted": True}


@router.post("/{session_id}/messages", response_model=AskResponse)
def append_message(
    session_id: str,
    payload: AskRequest,
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> AskResponse:
    """会话内追问：历史注入生成上下文（F-07）。"""
    _ensure_owner(container, session_id, user)
    answer = container.qa.ask(
        payload.question,
        user,
        session_id=session_id,
        persist_question=payload.persist_question,
    )
    return to_ask_response(
        answer,
        disclaimer=container.settings.disclaimer_text,
        session_id=session_id,
    )
