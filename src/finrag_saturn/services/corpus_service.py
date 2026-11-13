"""语料管理用例（F-09）：文档全生命周期、解析质量报告与索引重建。"""
from __future__ import annotations

from collections import Counter
from typing import Any

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.exceptions import NotFoundError
from finrag_saturn.core.protocols import AuditLogger, Indexer
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.observability import monitor
from finrag_saturn.types import Document, IndexStats, ParseStatus


def _document_view(doc: Document) -> dict[str, Any]:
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
        "page_count": doc.meta.get("page_count"),
        "chunk_count": doc.meta.get("chunk_count"),
    }


class CorpusService:
    def __init__(
        self,
        *,
        store: SqliteStore,
        indexer: Indexer,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.store = store
        self.indexer = indexer
        self._audit = AuditService(audit_logger) if audit_logger is not None else None

    def list_documents(self, *, corpus_id: str | None = None) -> list[dict[str, Any]]:
        return [
            _document_view(doc)
            for doc in self.store.list_documents(corpus_id=corpus_id)
        ]

    def get_document(self, document_id: str) -> dict[str, Any]:
        doc = self.store.get_document(document_id)
        if doc is None:
            raise NotFoundError(f"文档不存在：{document_id}")
        return _document_view(doc)

    def delete_document(self, document_id: str, *, user_id: str = "system") -> None:
        doc = self.store.get_document(document_id)
        if doc is None:
            raise NotFoundError(f"文档不存在：{document_id}")
        self.indexer.delete_document(document_id)
        self.store.delete_document(document_id)
        if self._audit is not None:
            self._audit.record(
                user_id=user_id,
                action=AuditAction.DOC_DELETE,
                resource=document_id,
                detail={"corpus_id": doc.corpus_id, "title": doc.title},
            )

    def quality_report(self, corpus_id: str) -> dict[str, Any]:
        """解析质量报告：状态分布 + 失败原因分类统计（F-09/R-01）。"""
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
        return {
            "corpus_id": corpus_id,
            "total": len(docs),
            "by_status": dict(by_status),
            "failure_reasons": dict(Counter(f["error_type"] for f in failures)),
            "failures": failures,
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
