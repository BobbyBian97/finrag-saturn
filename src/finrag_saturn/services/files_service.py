"""文件上传用例：流式校验/哈希、按内容去重、存储落盘与孤儿释放。"""
from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import (
    FileTooLargeError,
    NotFoundError,
    ProviderError,
    UnsupportedFormatError,
    ValidationError,
)
from finrag_saturn.core.ingest.formats import (
    UPLOAD_FORMATS,
    filename_extension,
    sanitize_filename,
)
from finrag_saturn.core.protocols import AuditLogger, StorageProvider
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.types import StoredFile

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 1024 * 1024
_LOG_NAME_LIMIT = 120


@dataclass
class UploadResult:
    """上传结果：record 为去重后的文件记录，deduplicated 表示复用已有内容。"""

    record: StoredFile
    deduplicated: bool


class FilesService:
    """文件存储中间层的用例服务；生命周期不提供列表/下载/直接删除 API。"""

    def __init__(
        self,
        *,
        store: SqliteStore,
        storage: StorageProvider,
        settings: Settings,
        temp_dir: str | Path | None = None,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.store = store
        self.storage = storage
        self.settings = settings
        self.temp_dir = Path(temp_dir or settings.upload_temp_dir or (
            Path(settings.data_dir) / "tmp"
        ))
        self._audit = AuditService(audit_logger) if audit_logger is not None else None

    # ---- 上传 ----

    def upload(
        self,
        *,
        filename: str,
        content_type: str,
        data: BinaryIO,
        created_by: str = "",
    ) -> UploadResult:
        """流式写入暂存并计算 SHA-256；同内容同后端复用 file_id。"""
        clean_name = sanitize_filename(filename)
        temp_path: Path | None = None
        digest = hashlib.sha256()
        size = 0
        try:
            fmt = filename_extension(clean_name)
            if fmt not in UPLOAD_FORMATS:
                supported = ", ".join(sorted(UPLOAD_FORMATS))
                raise UnsupportedFormatError(
                    f"不支持的文档格式：{fmt or '(无扩展名)'}；已支持：{supported}"
                )

            try:
                self.temp_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ProviderError(
                    f"上传暂存目录不可用：{self.temp_dir}（{exc}）"
                ) from exc

            temp_path = self.temp_dir / f".upload-{uuid.uuid4().hex}.part"
            with open(temp_path, "wb") as handle:
                while True:
                    chunk = data.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > self.settings.max_upload_bytes:
                        raise FileTooLargeError(
                            "上传文件超过大小上限 "
                            f"{self.settings.max_upload_bytes} 字节"
                        )
                    digest.update(chunk)
                    handle.write(chunk)
            if size == 0:
                raise ValidationError("上传文件为空")

            sha256 = digest.hexdigest()
            record, deduplicated = self._persist(
                temp_path, sha256, clean_name, content_type, size, created_by
            )
        except Exception as exc:  # noqa: BLE001 - 失败留痕后原样抛出
            # 仅记录清洗/截断后的文件名、大小与异常类型/原因；不记录密钥或内容。
            logger.warning(
                "文件上传失败 name=%s size=%s error=%s: %s",
                clean_name[:_LOG_NAME_LIMIT],
                size,
                type(exc).__name__,
                exc,
            )
            raise
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:  # pragma: no cover - 清理失败不掩盖主错误
                    logger.warning("上传暂存清理失败：%s", temp_path)

        if self._audit is not None:
            self._audit.record(
                user_id=created_by or "system",
                action=AuditAction.FILE_UPLOAD,
                resource=record.id,
                detail={
                    "file_id": record.id,
                    "sha256": record.sha256,
                    "size_bytes": record.size_bytes,
                    "original_name": record.original_name,
                    "content_type": record.content_type,
                    "storage_backend": record.storage_backend,
                    "deduplicated": deduplicated,
                },
            )
        logger.info(
            "文件上传完成 file_id=%s sha=%s size=%s backend=%s dedup=%s user=%s",
            record.id,
            record.sha256[:12],
            record.size_bytes,
            record.storage_backend,
            deduplicated,
            created_by or "system",
        )
        return UploadResult(record=record, deduplicated=deduplicated)

    def _persist(
        self,
        temp_path: Path,
        sha256: str,
        original_name: str,
        content_type: str,
        size: int,
        created_by: str,
    ) -> tuple[StoredFile, bool]:
        existing = self.store.get_file_by_sha(sha256, self.storage.backend)
        if existing is not None:
            if not self.storage.exists(existing.storage_key):
                # 记录在但对象缺失：用本次内容自愈，不产生新 file_id。
                with open(temp_path, "rb") as handle:
                    self.storage.put(
                        existing.storage_key,
                        handle,
                        content_type=existing.content_type or content_type,
                    )
            return existing, True

        key = self._storage_key(sha256)
        with open(temp_path, "rb") as handle:
            self.storage.put(key, handle, content_type=content_type)
        candidate = StoredFile(
            id=uuid.uuid4().hex,
            sha256=sha256,
            storage_backend=self.storage.backend,
            storage_key=key,
            original_name=original_name,
            content_type=content_type,
            size_bytes=size,
            created_by=created_by,
        )
        if self.store.save_file(candidate):
            return candidate, False
        # 并发上传同内容：唯一约束兜底，复用已落库记录。
        winner = self.store.get_file_by_sha(sha256, self.storage.backend)
        return (winner or candidate), True

    def _storage_key(self, sha256: str) -> str:
        prefix = "/".join(
            part for part in self.settings.storage_prefix.strip("/").split("/") if part
        )
        return f"{prefix}/{sha256[:2]}/{sha256}" if prefix else f"{sha256[:2]}/{sha256}"

    # ---- 状态与生命周期 ----

    def status(self) -> dict[str, Any]:
        available = True
        detail = ""
        try:
            self.storage.check_ready()
        except Exception as exc:  # noqa: BLE001 - 状态端点不得因存储不可达 500
            available = False
            detail = str(exc)
            logger.warning("文件存储不可用：%s", exc)
        return {
            "backend": self.storage.backend,
            "available": available,
            "detail": detail,
            "bucket": self.settings.storage_bucket,
            "prefix": self.settings.storage_prefix,
            "max_upload_bytes": self.settings.max_upload_bytes,
        }

    def release_if_orphan(self, file_id: str) -> bool:
        """文档删除后按配置释放无引用文件；失败仅告警，不影响文档删除。"""
        if not self.settings.storage_delete_on_document_delete:
            return False
        record = self.store.get_file(file_id)
        if record is None:
            return False
        if self.store.count_documents_by_file(file_id) > 0:
            return False
        if record.storage_backend != self.storage.backend:
            logger.warning(
                "跳过孤儿文件释放：file_id=%s 存储后端 %s 与当前 %s 不一致",
                file_id,
                record.storage_backend,
                self.storage.backend,
            )
            return False
        try:
            self.storage.delete(record.storage_key)
            self.store.delete_file(file_id)
        except ProviderError as exc:
            logger.warning("孤儿文件释放失败 file_id=%s：%s", file_id, exc)
            return False
        logger.info(
            "已释放孤儿文件 file_id=%s sha=%s backend=%s",
            file_id,
            record.sha256[:12],
            record.storage_backend,
        )
        return True

    def get(self, file_id: str) -> StoredFile:
        record = self.store.get_file(file_id)
        if record is None:
            raise NotFoundError(f"文件不存在：{file_id}")
        return record
