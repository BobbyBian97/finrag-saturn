"""审计路由（F-11）。M3 点亮。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from finrag_saturn.api.deps import get_current_user
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


@router.get("/events", status_code=501)
def list_events(user: User = Depends(get_current_user)) -> None:
    raise HTTPException(status_code=501, detail="M3 治理补全点亮")
