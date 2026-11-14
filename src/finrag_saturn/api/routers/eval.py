"""评测路由（F-12）。二期点亮。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from finrag_saturn.api.deps import get_management_user
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1/eval", tags=["eval"])


@router.post("/runs", status_code=501)
def create_run(user: User = Depends(get_management_user)) -> None:
    raise HTTPException(status_code=501, detail="二期实现（FRS-RA-003 第 13 章）")
