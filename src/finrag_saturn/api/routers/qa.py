"""问答路由（F-04~06/F-08）。M2 点亮。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from finrag_saturn.api.deps import get_current_user
from finrag_saturn.api.schemas import AskRequest
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1/qa", tags=["qa"])


@router.post("/ask", status_code=501)
def ask(payload: AskRequest, user: User = Depends(get_current_user)) -> None:
    raise HTTPException(status_code=501, detail="M2 问答纵切点亮（FRS-RA-003 第 13 章）")
