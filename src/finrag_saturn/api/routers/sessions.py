"""会话路由（F-07）。M2 点亮。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from finrag_saturn.api.deps import get_current_user
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1/qa/sessions", tags=["sessions"])


@router.get("", status_code=501)
def list_sessions(user: User = Depends(get_current_user)) -> None:
    raise HTTPException(status_code=501, detail="M2 问答纵切点亮")


@router.delete("/{session_id}", status_code=501)
def delete_session(session_id: str, user: User = Depends(get_current_user)) -> None:
    raise HTTPException(status_code=501, detail="M2 问答纵切点亮")


@router.post("/{session_id}/messages", status_code=501)
def append_message(session_id: str, user: User = Depends(get_current_user)) -> None:
    raise HTTPException(status_code=501, detail="M2 问答纵切点亮")
