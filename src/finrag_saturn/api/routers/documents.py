"""文档与索引路由（F-01/F-03/F-09）：接入、列表、状态、删除、重建。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from finrag_saturn.api.deps import (
    get_container,
    get_current_user,
    get_management_user,
)
from finrag_saturn.api.schemas import (
    AsyncIngestOut,
    DocumentCreate,
    DocumentOut,
    DocumentPatchRequest,
    IndexRebuildRequest,
    IndexStatsOut,
)
from finrag_saturn.bootstrap import Container
from finrag_saturn.core.exceptions import PermissionDeniedError
from finrag_saturn.core.security.audit import AuditAction
from finrag_saturn.types import DataLevel, User

router = APIRouter(prefix="/api/v1", tags=["documents"])


def _visible(container: Container, user: User, view: dict) -> bool:
    access = container.authorizer.access_filter(user)
    if access.is_empty:
        return False
    return access.allows(view["corpus_id"], DataLevel(view["data_level"]))


@router.post("/documents", response_model=DocumentOut)
def create_document(
    payload: DocumentCreate,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> DocumentOut:
    """登记并同步接入文档（pdf/docx/html/xlsx/csv/txt/md；OFD 明确报错）。

    来源二选一：服务器路径 source_uri，或已上传文件 file_id（upload://<id>）。
    同步请求经 ``IngestRunner.run_sync`` 与异步端点共享单 worker 队列和去重：
    同源在飞期间不会重复解析，但可能排在已在飞的异步任务之后串行执行。
    """
    container.authorizer.authorize(user, AuditAction.DOC_UPLOAD, payload.corpus_id)
    if payload.file_id:
        document_id = container.ingest_runner.run_sync(
            None,
            file_id=payload.file_id,
            corpus_id=payload.corpus_id,
            title=payload.title,
            data_level=payload.data_level,
            created_by=user.id,
            effective_date=payload.effective_date,
            expiry_date=payload.expiry_date,
            timeout=container.settings.ingest_sync_timeout,
        )
    else:
        document_id = container.ingest_runner.run_sync(
            payload.source_uri,
            corpus_id=payload.corpus_id,
            title=payload.title,
            data_level=payload.data_level,
            created_by=user.id,
            effective_date=payload.effective_date,
            expiry_date=payload.expiry_date,
            meta={"format": payload.format} if payload.format else None,
            timeout=container.settings.ingest_sync_timeout,
        )
    return DocumentOut.model_validate(container.corpus.get_document(document_id))


@router.post(
    "/documents/async",
    response_model=AsyncIngestOut,
    status_code=202,
    responses={
        202: {
            "description": "文档已登记并入队，后台异步接入",
            "headers": {
                "Location": {
                    "description": "文档状态轮询路径",
                    "schema": {"type": "string"},
                }
            },
        }
    },
)
def create_document_async(
    payload: DocumentCreate,
    response: Response,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> AsyncIngestOut:
    """异步接入：登记 PENDING 并入队后立即返回 202。

    解析/索引由后台单 worker 执行；状态通过 Location 指向的 /status 端点轮询。
    同来源在飞期间重复提交返回同一 document_id，deduplicated=True。
    """
    container.authorizer.authorize(user, AuditAction.DOC_UPLOAD, payload.corpus_id)
    if payload.file_id:
        document_id, deduplicated = container.ingest_runner.enqueue(
            None,
            file_id=payload.file_id,
            corpus_id=payload.corpus_id,
            title=payload.title,
            data_level=payload.data_level,
            created_by=user.id,
            effective_date=payload.effective_date,
            expiry_date=payload.expiry_date,
        )
    else:
        document_id, deduplicated = container.ingest_runner.enqueue(
            payload.source_uri,
            corpus_id=payload.corpus_id,
            title=payload.title,
            data_level=payload.data_level,
            created_by=user.id,
            effective_date=payload.effective_date,
            expiry_date=payload.expiry_date,
            meta={"format": payload.format} if payload.format else None,
        )
    view = container.corpus.get_document(document_id)
    response.headers["Location"] = f"/api/v1/documents/{document_id}/status"
    return AsyncIngestOut.model_validate({**view, "deduplicated": deduplicated})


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


@router.get("/documents/{document_id}/chunks", response_model=list[dict])
def list_document_chunks(
    document_id: str,
    limit: int = 20,
    offset: int = 0,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> list[dict]:
    """管理端切片审计：分页返回切片摘要。"""
    view = container.corpus.get_document(document_id)
    if not _visible(container, user, view):
        raise PermissionDeniedError("无权查看该文档")
    return container.corpus.list_chunks(
        document_id, limit=limit, offset=offset
    )


@router.get("/documents/{document_id}/chunks/{chunk_id}", response_model=dict)
def get_document_chunk(
    document_id: str,
    chunk_id: str,
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> dict:
    """原文预览：返回完整切片文本与页码/章节/锚点（需具备文档可见权）。"""
    view = container.corpus.get_document(document_id)
    if not _visible(container, user, view):
        raise PermissionDeniedError("无权查看该文档")
    return container.corpus.get_chunk(document_id, chunk_id)


@router.patch("/documents/{document_id}", response_model=DocumentOut)
def update_document(
    document_id: str,
    payload: DocumentPatchRequest,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> DocumentOut:
    """R-06：更新有效期；数据分级/标题变更需重新接入。"""
    container.authorizer.authorize(user, AuditAction.DOC_UPDATE, document_id)
    view = container.corpus.update_document_metadata(
        document_id,
        changes=payload.model_dump(exclude_unset=True),
        user_id=user.id,
    )
    return DocumentOut.model_validate(view)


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
