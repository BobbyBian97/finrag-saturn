"""文档与索引路由（F-01/F-03/F-09）：接入、列表、状态、删除、重建。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from finrag_saturn.api.deps import get_container, get_management_user
from finrag_saturn.api.schemas import (
    DocumentCreate,
    DocumentOut,
    IndexRebuildRequest,
    IndexStatsOut,
)
from finrag_saturn.bootstrap import Container
from finrag_saturn.core.security.audit import AuditAction
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1", tags=["documents"])


def _visible(container: Container, user: User, view: dict) -> bool:
    access = container.authorizer.access_filter(user)
    if not access.allowed_corpuses or not access.allowed_levels:
        return False
    corpus_ok = "*" in access.allowed_corpuses or view["corpus_id"] in access.allowed_corpuses
    level_ok = view["data_level"] in {level.value for level in access.allowed_levels}
    return corpus_ok and level_ok


@router.post("/documents", response_model=DocumentOut)
def create_document(
    payload: DocumentCreate,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> DocumentOut:
    """登记并同步接入文档（pdf/docx/html/xlsx/csv/txt/md；OFD 明确报错）。"""
    container.authorizer.authorize(user, AuditAction.DOC_UPLOAD, payload.corpus_id)
    document_id = container.ingest.ingest(
        payload.source_uri,
        corpus_id=payload.corpus_id,
        title=payload.title,
        data_level=payload.data_level,
        created_by=user.id,
        effective_date=payload.effective_date,
        expiry_date=payload.expiry_date,
        meta={"format": payload.format} if payload.format else None,
    )
    return DocumentOut.model_validate(container.corpus.get_document(document_id))


@router.get("/documents", response_model=list[DocumentOut])
def list_documents(
    corpus_id: str | None = None,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> list[DocumentOut]:
    """文档列表（按调用者权限过滤，F-10）。"""
    views = container.corpus.list_documents(corpus_id=corpus_id)
    return [
        DocumentOut.model_validate(view)
        for view in views
        if _visible(container, user, view)
    ]


@router.get("/documents/quality", response_model=dict)
def quality_report(
    corpus_id: str,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> dict:
    """解析质量报告：状态分布与失败原因分类（F-09，仅系统管理员）。"""
    container.authorizer.authorize(user, AuditAction.DOC_READ, f"quality:{corpus_id}")
    return container.corpus.quality_report(corpus_id)


@router.get("/documents/{document_id}/status", response_model=DocumentOut)
def document_status(
    document_id: str,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> DocumentOut:
    """解析与索引状态查询（F-03/F-09）。"""
    view = container.corpus.get_document(document_id)
    if not _visible(container, user, view):
        from finrag_saturn.core.exceptions import PermissionDeniedError

        raise PermissionDeniedError("无权查看该文档")
    return DocumentOut.model_validate(view)


@router.delete("/documents/{document_id}")
def delete_document(
    document_id: str,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> dict[str, bool]:
    """删除文档及其索引（F-09）。"""
    container.authorizer.authorize(user, AuditAction.DOC_DELETE, document_id)
    container.corpus.delete_document(document_id, user_id=user.id)
    return {"deleted": True}


@router.post("/index/rebuild", response_model=IndexStatsOut)
def rebuild_index(
    payload: IndexRebuildRequest | None = None,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> IndexStatsOut:
    """全量重建索引（F-03）。"""
    corpus_id = payload.corpus_id if payload is not None else "*"
    container.authorizer.authorize(user, AuditAction.INDEX_REBUILD, corpus_id)
    stats = container.corpus.rebuild_index(corpus_id, user_id=user.id)
    return IndexStatsOut.model_validate(stats, from_attributes=True)


@router.get("/index/stats", response_model=list[IndexStatsOut])
def index_stats(
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> list[IndexStatsOut]:
    """索引统计（F-03，仅系统管理员）。"""
    container.authorizer.authorize(user, AuditAction.INDEX_READ, "index")
    return [
        IndexStatsOut.model_validate(stats, from_attributes=True)
        for stats in container.corpus.index_stats()
    ]
