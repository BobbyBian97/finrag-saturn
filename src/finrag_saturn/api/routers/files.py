"""文件存储路由：multipart 上传（仅 sysadmin）与存储状态。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, UploadFile

from finrag_saturn.api.deps import get_container, get_management_user
from finrag_saturn.api.schemas import FileOut, StorageStatusOut
from finrag_saturn.bootstrap import Container
from finrag_saturn.core.security.audit import AuditAction
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1", tags=["files"])


@router.post("/files", response_model=FileOut)
def upload_file(
    file: UploadFile = File(...),
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> FileOut:
    """上传文件到当前存储后端；同内容同后端返回同一 file_id（deduplicated）。"""
    container.authorizer.authorize(user, AuditAction.FILE_UPLOAD, "files")
    result = container.files.upload(
        filename=file.filename or "",
        content_type=file.content_type or "",
        data=file.file,
        created_by=user.id,
    )
    record = result.record
    return FileOut(
        file_id=record.id,
        sha256=record.sha256,
        size_bytes=record.size_bytes,
        original_name=record.original_name,
        content_type=record.content_type,
        storage_backend=record.storage_backend,
        deduplicated=result.deduplicated,
        created_at=record.created_at,
    )


@router.get("/storage/status", response_model=StorageStatusOut)
def storage_status(
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> StorageStatusOut:
    """存储后端可用性（仅 sysadmin；存储不可达返回 available=false 而非 500）。"""
    container.authorizer.authorize(user, AuditAction.DOC_READ, "storage")
    return StorageStatusOut(**container.files.status())
