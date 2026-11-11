"""文档与索引路由（F-01/F-03/F-09）。M1/M3 点亮。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from finrag_saturn.api.deps import get_current_user
from finrag_saturn.api.schemas import DocumentCreate
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1", tags=["documents"])


@router.post("/documents", status_code=501)
def create_document(
    payload: DocumentCreate, user: User = Depends(get_current_user)
) -> None:
    raise HTTPException(status_code=501, detail="M1 接入纵切点亮")


@router.get("/documents", status_code=501)
def list_documents(user: User = Depends(get_current_user)) -> None:
    raise HTTPException(status_code=501, detail="M1 接入纵切点亮")


@router.delete("/documents/{document_id}", status_code=501)
def delete_document(document_id: str, user: User = Depends(get_current_user)) -> None:
    raise HTTPException(status_code=501, detail="M3 治理补全点亮")


@router.get("/documents/{document_id}/status", status_code=501)
def document_status(document_id: str, user: User = Depends(get_current_user)) -> None:
    raise HTTPException(status_code=501, detail="M1 接入纵切点亮")


@router.post("/index/rebuild", status_code=501)
def rebuild_index(user: User = Depends(get_current_user)) -> None:
    raise HTTPException(status_code=501, detail="M1 接入纵切点亮")


@router.get("/index/stats", status_code=501)
def index_stats(user: User = Depends(get_current_user)) -> None:
    raise HTTPException(status_code=501, detail="M1 接入纵切点亮")
