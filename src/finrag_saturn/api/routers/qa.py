"""问答路由（F-04~06/F-08）：单轮问答与会话内追问共用统一响应模型。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from finrag_saturn.api.deps import get_container, get_current_user
from finrag_saturn.api.schemas import AskRequest, AskResponse, to_ask_response
from finrag_saturn.bootstrap import Container
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1/qa", tags=["qa"])


@router.post("/ask", response_model=AskResponse)
def ask(
    payload: AskRequest,
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> AskResponse:
    """单轮问答（携带 session_id 时复用会话历史）。"""
    answer = container.qa.ask(payload.question, user, session_id=payload.session_id)
    return to_ask_response(
        answer,
        disclaimer=container.settings.disclaimer_text,
        session_id=payload.session_id,
    )
