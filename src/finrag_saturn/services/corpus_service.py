"""语料管理用例（F-09）：文档全生命周期、解析质量报告与索引重建。"""
from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from finrag_saturn.core.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from finrag_saturn.core.ingest.validity import parse_iso_date
from finrag_saturn.core.protocols import AuditLogger, Indexer, PersistentStore
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.observability import monitor
from finrag_saturn.services.files_service import FilesService
from finrag_saturn.types import Document, IndexStats, ParseStatus

logger = logging.getLogger(__name__)


def _document_view(
    doc: Document, *, original_name: str | None = None
) -> dict[str, Any]:
    # 解析产物只在成功索引后对外可见：提交失败/中断时 meta 可能残留本次
    # 解析结果，但索引并未写入，不能把块数当作已生效数据展示。
    indexed = doc.parse_status is ParseStatus.INDEXED
    return {
        "id": doc.id,
        "corpus_id": doc.corpus_id,
        "title": doc.title,
        "source_uri": doc.source_uri,
        "format": doc.format,
        "data_level": doc.data_level.value,
        "parse_status": doc.parse_status.value,
        "version": doc.version,
        "effective_date": doc.effective_date,
        "expiry_date": doc.expiry_date,
        "created_by": doc.created_by,
        "created_at": doc.created_at,
        "error": doc.meta.get("error"),
        "error_type": doc.meta.get("error_type"),
        "page_count": doc.meta.get("page_count") if indexed else None,
        "chunk_count": doc.meta.get("chunk_count") if indexed else None,
        "file_id": doc.file_id,
        "sha256": doc.sha256,
        "original_name": original_name,
    }


class CorpusService:
    def __init__(
        self,
        *,
        store: PersistentStore,
        indexer: Indexer,
        audit_logger: AuditLogger | None = None,
        files: FilesService | None = None,
    ) -> None:
        self.store = store
        self.indexer = indexer
        self.files = files
        self._audit = AuditService(audit_logger) if audit_logger is not None else None

    def _view(self, doc: Document) -> dict[str, Any]:
        """文档视图：补充原始文件名，供管理端识别同名重复上传。"""
        original_name: str | None = None
        if doc.file_id:
            stored = self.store.get_file(doc.file_id)
            if stored is not None:
                original_name = stored.original_name
        return _document_view(doc, original_name=original_name)

    def list_documents(self, *, corpus_id: str | None = None) -> list[dict[str, Any]]:
        return [
            self._view(doc)
            for doc in self.store.list_documents(corpus_id=corpus_id)
        ]

    def get_document(self, document_id: str) -> dict[str, Any]:
        doc = self.store.get_document(document_id)
        if doc is None:
            raise NotFoundError(f"文档不存在：{document_id}")
        return self._view(doc)

    def list_chunks(
        self, document_id: str, *, limit: int = 20, offset: int = 0
    ) -> list[dict[str, Any]]:
        """管理端切片审计：返回切片摘要（正文截断 400 字）。"""
        if self.store.get_document(document_id) is None:
            raise NotFoundError(f"文档不存在：{document_id}")
        lister = getattr(self.store, "list_chunks", None)
        chunks = (
            lister(document_id, limit=limit, offset=offset)
            if lister is not None
            else []
        )
        return [
            {
                "chunk_id": chunk.id,
                "seq": chunk.seq,
                "page": chunk.page,
                "section": chunk.section,
                "is_table": chunk.is_table,
                "text": chunk.text[:400],
                "anchor": chunk.anchor,
            }
            for chunk in chunks
        ]

    def get_chunk(self, document_id: str, chunk_id: str) -> dict[str, Any]:
        """原文预览：按 (doc_id, chunk_id) 返回完整切片与定位信息。"""
        getter = getattr(self.store, "get_chunk", None)
        row = getter(chunk_id) if getter is not None else None
        if row is None or row[0].doc_id != document_id:
            raise NotFoundError(f"切片不存在：{document_id}/{chunk_id}")
        chunk, corpus_id, data_level = row
        return {
            "chunk_id": chunk.id,
            "doc_id": chunk.doc_id,
            "corpus_id": corpus_id,
            "data_level": data_level,
            "seq": chunk.seq,
            "text": chunk.text,
            "page": chunk.page,
            "section": chunk.section,
            "anchor": chunk.anchor,
            "is_table": chunk.is_table,
        }

    def update_document_metadata(
        self,
        document_id: str,
        *,
        changes: dict[str, Any],
        user_id: str = "system",
    ) -> dict[str, Any]:
        """R-06：更新有效期（effective/expiry），无需重建索引。

        数据分级变更会影响引擎 payload 与权限过滤，必须走重新接入；此处
        只接受日期字段，其他字段一律 400，避免“改了但没生效”的假象。
        """
        doc = self.store.get_document(document_id)
        if doc is None:
            raise NotFoundError(f"文档不存在：{document_id}")
        allowed = {"effective_date", "expiry_date"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValidationError(
                "仅支持更新 effective_date / expiry_date；"
                "数据分级/标题变更当前需以新文档重新接入"
                "（同源重提会保留原分级，不能用于改级）"
            )
        applied: dict[str, Any] = {}
        for key in allowed:
            if key not in changes:
                continue
            value = changes[key]
            if value in (None, ""):
                setattr(doc, key, None)
                applied[key] = None
                continue
            parsed = parse_iso_date(value)
            if parsed is None:
                raise ValidationError(f"{key} 必须是 ISO 日期（YYYY-MM-DD）")
            setattr(doc, key, parsed.isoformat())
            applied[key] = parsed.isoformat()
        start = parse_iso_date(doc.effective_date)
        end = parse_iso_date(doc.expiry_date)
        if start is not None and end is not None and start > end:
            raise ValidationError("effective_date 不得晚于 expiry_date")
        # 只更新日期列：save_document 是 UPSERT，会整行覆盖 version/status，
        # 与并发删除/重接入竞态时可能复活已删文档或回滚版本。
        updater = getattr(self.store, "update_document_dates", None)
        if updater is None:  # pragma: no cover - 两个正式 store 均实现
            raise ValidationError("当前存储后端不支持日期更新")
        if not updater(
            document_id,
            effective_date=doc.effective_date,
            expiry_date=doc.expiry_date,
        ):
            raise NotFoundError(f"文档不存在：{document_id}")
        fresh = self.store.get_document(document_id)
        if fresh is None:
            raise NotFoundError(f"文档不存在：{document_id}")
        if self._audit is not None:
            self._audit.record(
                user_id=user_id,
                action=AuditAction.DOC_UPDATE,
                resource=document_id,
                detail={"changes": applied, "corpus_id": fresh.corpus_id},
            )
        return self._view(fresh)

    def delete_document(self, document_id: str, *, user_id: str = "system") -> None:
        """删除文档行、切片与统计，随后释放孤立文件并写审计（删除是最终态）。

        顺序与原因：
        1. ``get_document`` 仅作 UX 前置守卫，先行给出 404/409 提示；
        2. ``delete_document_if_terminal`` 用单条条件 DELETE 原子裁决「删除 vs
           重提」：仅当行仍为 indexed/failed 时删除。行已被重提置为
           pending/parsing/indexing 时返回 False（409），不破坏重提；删除赢得
           裁决后，重提的后续条件写都会因行不存在而失败，不会再有新切片落库；
        3. **行删除成功后**才清理索引切片并刷新统计：此时行已不存在，按
           ``corpus_id`` 兜底刷新，doc_count/chunk_count 均归零，避免「先删索引、
           行还在」时统计不下降。
        索引清理抛错时行保持已删除并上抛异常，不回滚行（删除是最终态）。
        """
        doc = self.store.get_document(document_id)
        if doc is None:
            raise NotFoundError(f"文档不存在：{document_id}")
        if doc.parse_status not in {ParseStatus.INDEXED, ParseStatus.FAILED}:
            raise ConflictError(
                f"文档正在接入中（当前状态：{doc.parse_status.value}），"
                "请等待接入完成或失败后再删除"
            )
        if not self.store.delete_document_if_terminal(document_id):
            raise ConflictError("文档状态已变化（可能正在重新接入），请稍后重试")
        try:
            self.indexer.delete_document(document_id, corpus_id=doc.corpus_id)
        except Exception:
            logger.exception("文档行已删除，但清理索引切片失败：%s", document_id)
            raise
        file_deleted = False
        if doc.file_id and self.files is not None:
            file_deleted = self.files.release_if_orphan(doc.file_id)
        if self._audit is not None:
            self._audit.record(
                user_id=user_id,
                action=AuditAction.DOC_DELETE,
                resource=document_id,
                detail={
                    "corpus_id": doc.corpus_id,
                    "title": doc.title,
                    "file_id": doc.file_id,
                    "file_deleted": file_deleted,
                },
            )

    def quality_report(self, corpus_id: str) -> dict[str, Any]:
        """解析质量报告：状态分布 + 失败原因 + 切片级质量审计（P0-6/n-4）。"""
        docs = self.store.list_documents(corpus_id=corpus_id)
        by_status = Counter(doc.parse_status.value for doc in docs)
        failures = [
            {
                "document_id": doc.id,
                "title": doc.title,
                "error_type": str(doc.meta.get("error_type", "Unknown")),
                "error": str(doc.meta.get("error", "")),
            }
            for doc in docs
            if doc.parse_status is ParseStatus.FAILED
        ]
        audits = [
            {
                "document_id": doc.id,
                "title": doc.title,
                "version": doc.version,
                **audit,
            }
            for doc in docs
            if doc.parse_status is ParseStatus.INDEXED
            and isinstance((audit := doc.meta.get("chunk_audit")), dict)
        ]
        total_chunks = sum(int(item.get("chunk_count", 0)) for item in audits)
        weighted_coverage = sum(
            float(item.get("section_coverage", 0.0))
            * int(item.get("chunk_count", 0))
            for item in audits
        )
        weighted_correct = sum(
            float(item.get("section_correct", 0.0))
            * int(item.get("chunk_count", 0))
            for item in audits
        )
        chunk_quality = {
            "audited_documents": len(audits),
            "chunks": total_chunks,
            "table_chunks": sum(
                int(item.get("table_chunks", 0)) for item in audits
            ),
            "tables_without_header": sum(
                int(item.get("tables_without_header", 0)) for item in audits
            ),
            "numeric_failed_documents": sum(
                1 for item in audits if not item.get(
                    "numeric_multiset_ok", True
                )
            ),
            "numeric_missing_total": sum(
                int(item.get("numeric_missing_count", 0)) for item in audits
            ),
            "section_coverage": (
                round(weighted_coverage / total_chunks, 4)
                if total_chunks
                else 0.0
            ),
            "section_correct": (
                round(weighted_correct / total_chunks, 4)
                if total_chunks
                else 0.0
            ),
            "warnings": dict(
                Counter(
                    warning
                    for item in audits
                    for warning in item.get("warnings", [])
                )
            ),
            "documents": audits,
        }
        return {
            "corpus_id": corpus_id,
            "total": len(docs),
            "by_status": dict(by_status),
            "failure_reasons": dict(Counter(f["error_type"] for f in failures)),
            "failures": failures,
            "chunk_quality": chunk_quality,
        }

    def rebuild_index(self, corpus_id: str = "*", *, user_id: str = "system") -> IndexStats:
        with monitor.span("index.rebuild", corpus_id=corpus_id or "*") as span:
            stats = self.indexer.rebuild(corpus_id or "*")
            span.set_attributes(
                {"doc_count": stats.doc_count, "chunk_count": stats.chunk_count}
            )
        if self._audit is not None:
            self._audit.record(
                user_id=user_id,
                action=AuditAction.INDEX_REBUILD,
                resource=corpus_id or "*",
                detail={
                    "doc_count": stats.doc_count,
                    "chunk_count": stats.chunk_count,
                },
            )
        return stats

    def index_stats(self) -> list[IndexStats]:
        return self.store.list_index_stats()
