"""接入用例（F-01~F-03）：加载→切片→索引的状态机编排。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.exceptions import IngestError
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.core.protocols import AuditLogger, Indexer
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.observability import monitor
from finrag_saturn.types import ChunkPolicy, DataLevel, ParseStatus


class IngestService:
    """单文档接入：pending → parsing → indexing → indexed / failed（状态可查询）。"""

    def __init__(
        self,
        *,
        loaders: LoaderRegistry,
        chunker: FixedWindowChunker,
        indexer: Indexer,
        store: SqliteStore,
        policy: ChunkPolicy | None = None,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.loaders = loaders
        self.chunker = chunker
        self.indexer = indexer
        self.store = store
        self.policy = policy
        self._audit = AuditService(audit_logger) if audit_logger is not None else None

    def ingest(
        self,
        source: str,
        *,
        corpus_id: str,
        title: str | None = None,
        data_level: str | DataLevel = DataLevel.INTERNAL,
        created_by: str = "",
        effective_date: str | None = None,
        expiry_date: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> str:
        """接入单个文档，返回 document_id；失败时状态置 failed 并抛 IngestError。"""
        path = Path(source)
        fmt = str((meta or {}).get("format") or path.suffix.lstrip(".")).lower()
        loader = self.loaders.loader_for(fmt)  # 不支持格式在登记前即报错（F-01）

        level = (
            data_level
            if isinstance(data_level, DataLevel)
            else DataLevel(str(data_level).lower())
        )
        with monitor.span("ingest.load", format=fmt):
            doc = loader.load(source, meta=meta)
        doc.corpus_id = corpus_id
        doc.data_level = level
        doc.created_by = created_by
        doc.effective_date = effective_date
        doc.expiry_date = expiry_date
        if title:
            doc.title = title

        existing = self.store.find_document_by_source(corpus_id, str(source))
        if existing is not None:
            # 同语料同来源重入：保留 document_id，版本递增并替换旧切片
            doc.id = existing.id
            doc.version = existing.version + 1
            doc.created_at = existing.created_at
        self.store.save_document(doc)

        chunks = []
        try:
            self.store.update_parse_status(doc.id, ParseStatus.PARSING)
            with monitor.span("ingest.chunk", format=fmt) as span:
                chunks = self.chunker.chunk(doc, policy=self.policy)
                span.set_attribute("chunks", len(chunks))
            if not chunks:
                raise IngestError("未提取到可索引文本（可能为扫描件或空文档）")

            self.store.update_parse_status(doc.id, ParseStatus.INDEXING)
            with monitor.span("ingest.index", chunks=len(chunks)):
                if existing is not None:
                    self.indexer.delete_document(doc.id)
                stats = self.indexer.upsert(chunks)
                self.store.save_index_stats(stats)
            self.store.update_parse_status(doc.id, ParseStatus.INDEXED)
            monitor.metrics.inc_counter(
                "finrag_ingest_total", labels=(("format", fmt), ("status", "ok"))
            )
        except Exception as exc:
            monitor.metrics.inc_counter(
                "finrag_ingest_total", labels=(("format", fmt), ("status", "failed"))
            )
            self.store.update_parse_status(
                doc.id,
                ParseStatus.FAILED,
                error=str(exc),
                error_type=type(exc).__name__,
            )
            if isinstance(exc, IngestError):
                raise
            raise IngestError(f"文档接入失败：{exc}") from exc

        if self._audit is not None:
            self._audit.record(
                user_id=created_by or "system",
                action=AuditAction.DOC_UPLOAD,
                resource=doc.id,
                detail={
                    "corpus_id": corpus_id,
                    "title": doc.title,
                    "format": doc.format,
                    "version": doc.version,
                    "chunks": len(chunks),
                    "data_level": level.value,
                },
            )
        return doc.id
