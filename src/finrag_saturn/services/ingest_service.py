"""接入用例（F-01~F-03）：加载→切片→索引的状态机编排。

两种来源：服务器本地路径（原语义不变）与已上传文件（file_id，经 StorageProvider
materialize 桥接只接受路径的 Parser）。

接入拆为两段以支撑异步执行：
- ``prepare``：校验来源并先把 PENDING 文档行落库，快速返回 document_id；
- ``process``：仅凭 document_id 从库重建上下文，解析、切片、索引并推进状态。

同步 ``ingest`` 仍按 prepare + process 执行，返回 document_id；失败抛 IngestError。
"""
from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Any

from finrag_saturn.core.exceptions import (
    ChunkAuditError,
    ConflictError,
    IngestError,
    NotFoundError,
    ProviderError,
    ValidationError,
)
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.formats import filename_extension
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.core.ingest.quality import ChunkAudit, audit_chunks
from finrag_saturn.core.protocols import (
    AuditLogger,
    Indexer,
    Loader,
    PersistentStore,
    StorageProvider,
)
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.observability import monitor
from finrag_saturn.types import (
    Chunk,
    ChunkPolicy,
    DataLevel,
    Document,
    ParseStatus,
    StoredFile,
)

logger = logging.getLogger(__name__)

# 持久化在 Document.meta 中的内部键：记录 prepare 阶段的来源上下文，供 process
# 从库重建时使用（标题来源、重提 attempt 快照）。
_INTERNAL_META = "_ingest"

# Loader 输出到 meta 的解析产物：重提时不得沿用旧值，避免新版本解析期间复用旧正文。
_PARSE_ARTIFACT_KEYS = frozenset(
    {
        "text",
        "blocks",
        "page_count",
        "chunk_count",
        "row_count",
        "sheet_count",
        "char_count",
        "warning",
        # DOCX 仅在新解析跳过 TOC 行数 >0 时写该键；重提无 TOC 时必须清理旧值。
        "skipped_toc_lines",
        # P0-6 切片审计结果：新版本失败时不得沿用旧版本的质量指标。
        "chunk_audit",
    }
)

# T2c：documents 在飞同源唯一部分索引（alembic t2c0001）。
_ACTIVE_SOURCE_CONSTRAINT = "uq_documents_active_source"


def _is_active_source_conflict(exc: BaseException) -> bool:
    """判断异常是否为在飞同源唯一索引（t2c0001）冲突。

    PgStore 把 psycopg 异常包装为 ``ProviderError``（``__cause__`` 保留原始
    错误）；按约束名精确匹配，其他唯一冲突（如主键碰撞）不受影响。SQLite
    没有该约束，任何异常都不命中、原样抛出，行为不变。
    """
    cause = getattr(exc, "__cause__", None)
    diag = getattr(cause, "diag", None)
    if diag is None:
        return False
    return getattr(diag, "constraint_name", None) == _ACTIVE_SOURCE_CONSTRAINT


class IngestService:
    """单文档接入：pending → parsing → indexing → indexed / failed（状态可查询）。"""

    def __init__(
        self,
        *,
        loaders: LoaderRegistry,
        chunker: FixedWindowChunker,
        indexer: Indexer,
        store: PersistentStore,
        policy: ChunkPolicy | None = None,
        audit_logger: AuditLogger | None = None,
        storage: StorageProvider | None = None,
        temp_dir: str | Path | None = None,
    ) -> None:
        self.loaders = loaders
        self.chunker = chunker
        self.indexer = indexer
        self.store = store
        self.policy = policy
        self.storage = storage
        self.temp_dir = Path(temp_dir) if temp_dir else None
        self._audit = AuditService(audit_logger) if audit_logger is not None else None

    # ---- 对外用例 ----

    def ingest(
        self,
        source: str | None = None,
        *,
        file_id: str | None = None,
        corpus_id: str,
        title: str | None = None,
        data_level: str | DataLevel = DataLevel.INTERNAL,
        created_by: str = "",
        effective_date: str | None = None,
        expiry_date: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> str:
        """服务级直调同步接入，返回 document_id；失败抛 IngestError。

        注意：本方法直接 prepare + process，不经过 ``IngestRunner`` 的在飞去重
        队列；API 同步端点改走 ``IngestRunner.run_sync``，与异步路径共享去重。
        服务级直调与 API/异步路径并发时没有跨路径去重，可能重复解析。
        """
        document_id = self.prepare(
            source,
            file_id=file_id,
            corpus_id=corpus_id,
            title=title,
            data_level=data_level,
            created_by=created_by,
            effective_date=effective_date,
            expiry_date=expiry_date,
            meta=meta,
        )
        self.process(document_id)
        self.raise_if_failed(document_id)
        # 接入过程可能在成功后段被旁路删除；此时不得向上返回幽灵 document_id。
        if self.store.get_document(document_id) is None:
            raise IngestError("文档在接入过程中已被删除")
        return document_id

    def prepare(
        self,
        source: str | None = None,
        *,
        file_id: str | None = None,
        corpus_id: str,
        title: str | None = None,
        data_level: str | DataLevel = DataLevel.INTERNAL,
        created_by: str = "",
        effective_date: str | None = None,
        expiry_date: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> str:
        """校验来源并先落库 PENDING 文档行，返回 document_id（不做解析）。

        首次接入创建新行。同语料同来源重提时只把旧行置为 PENDING，不改旧行的
        title / version / data_level / 日期等业务字段；旧 meta 保留（含上一成功
        版本的解析产物，失败回滚后仍可查询），只剔除 error/error_type，并在
        ``meta["_ingest"]["attempt"]`` 写入本次尝试快照（基准版本/状态/标题、
        本次显式标题、自动标题、格式与文件身份等），供 process 在解析失败时回滚、
        提交成功后再升版本并应用标题。调用方传入的 user_meta 中的解析产物键一律
        忽略，避免外部伪造正文。

        重提尾部使用条件写（仅更新已存在行）：取到 existing 之后行被删除时抛
        ``ConflictError``（API 409），绝不通过 UPSERT 把已删行重新插入。

        多进程并发双插（T2c，PG 部分唯一索引 t2c0001）：两个 API 进程同时
        prepare 同一新来源时，后插方触发在飞同源唯一约束冲突 → 重新
        ``find_document_by_source`` 后落入下方「已存在条件更新」分支，收敛为
        同一 document_id；绝不把冲突暴露为 500。SQLite 无该约束，行为不变。
        """
        user_meta = {
            key: value
            for key, value in dict(meta or {}).items()
            if key not in _PARSE_ARTIFACT_KEYS
        }
        file_record: StoredFile | None = None
        auto_title: str | None = None

        if file_id:
            if self.storage is None:
                raise ValidationError("未配置文件存储后端")
            file_record = self.store.get_file(file_id)
            if file_record is None:
                raise NotFoundError(f"文件不存在：{file_id}")
            if str(file_record.storage_backend) != str(self.storage.backend):
                raise ProviderError(
                    f"文件 {file_id} 的存储后端为 {file_record.storage_backend}，"
                    f"当前后端为 {self.storage.backend}；请切回原后端或重新上传文件"
                )
            fmt = filename_extension(file_record.original_name)
            self._select_loader(fmt)  # 不支持格式在登记前即报错（F-01）
            source_uri = f"upload://{file_id}"
            # 文件方式忽略客户端 format（身份由 original_name 后缀决定）。
            user_meta.pop("format", None)
            auto_title = Path(file_record.original_name).stem
            pending_title = title or auto_title
        else:
            if source is None:
                raise ValidationError("必须提供服务器路径 source 或已上传文件 file_id")
            path = Path(source)
            fmt = str(user_meta.get("format") or path.suffix.lstrip(".")).lower()
            self._select_loader(fmt)
            source_uri = str(source)
            pending_title = title or path.stem

        try:
            level = (
                data_level
                if isinstance(data_level, DataLevel)
                else DataLevel(str(data_level).lower())
            )
        except ValueError as exc:
            allowed = "、".join(level.value for level in DataLevel)
            raise ValidationError(
                f"无效的数据分级：{data_level}；可选：{allowed}"
            ) from exc

        existing = self.store.find_document_by_source(corpus_id, source_uri)
        if existing is None:
            internal: dict[str, Any] = {
                "title_mode": "explicit" if title else "auto",
                "auto_title": auto_title,  # 文件方式无显式标题时以原始文件名兜底
                "explicit_title": title,
            }
            doc = Document(
                id=uuid.uuid4().hex,
                corpus_id=corpus_id,
                title=pending_title,
                source_uri=source_uri,
                format=fmt,
                data_level=level,
                parse_status=ParseStatus.PENDING,
                effective_date=effective_date,
                expiry_date=expiry_date,
                created_by=created_by,
                meta={**user_meta, _INTERNAL_META: internal},
                file_id=file_record.id if file_record is not None else None,
                sha256=file_record.sha256 if file_record is not None else None,
            )
            try:
                self.store.save_document(doc)
                return doc.id
            except Exception as exc:
                if not _is_active_source_conflict(exc):
                    raise
                # 并发对手已抢先插入同源 active 行：重新取行并落入下方
                # 「已存在条件更新」分支，两路 prepare 收敛为同一 document_id。
                existing = self.store.find_document_by_source(corpus_id, source_uri)
                if existing is None:
                    # 对手事务已回滚：按原样抛出，由调用方/重试语义兜底。
                    raise
                logger.info(
                    "同源并发接入收敛：corpus=%s source=%s → document_id=%s",
                    corpus_id,
                    source_uri,
                    existing.id,
                )

        # 重提：旧行仅置 PENDING，业务字段与旧解析产物保持不变（失败可回滚）。
        old_internal, _ = self._split_state(existing)
        auto_candidate = auto_title
        if auto_candidate is None and source is not None:
            auto_candidate = Path(source).stem
        base_title_mode = old_internal.get("title_mode")
        if base_title_mode not in {"explicit", "auto"}:
            # 旧库没有内部标题来源时按自动候选兜底：不同则视为显式，优先保留旧标题。
            base_title_mode = (
                "auto"
                if auto_candidate is not None and existing.title == auto_candidate
                else "explicit"
            )
        # 保留旧解析产物：解析/提交失败回滚后，上一成功版本的 text/blocks 等
        # 仍在行内可查询；成功提交时由 loaded.meta（含新产物）整体覆盖。
        base_meta = {
            key: value
            for key, value in existing.meta.items()
            if key not in {"error", "error_type", _INTERNAL_META}
        }
        attempt = {
            "status": "prepared",
            "base_version": existing.version,
            "base_status": existing.parse_status.value,
            "base_title": existing.title,
            "base_title_mode": base_title_mode,
            "explicit_title": title or None,
            "auto_title": auto_title,
            "format": fmt,
            "file_id": file_record.id if file_record is not None else existing.file_id,
            "sha256": (
                file_record.sha256 if file_record is not None else existing.sha256
            ),
            "meta": dict(user_meta),
        }
        internal = {
            # 本次显式标题提交成功前不生效；title_mode 继续表示基准标题来源。
            "title_mode": base_title_mode,
            "auto_title": (
                auto_title if auto_title is not None else old_internal.get("auto_title")
            ),
            "explicit_title": title,
            "attempt": attempt,
        }
        doc = Document(
            id=existing.id,
            corpus_id=existing.corpus_id,
            title=existing.title,
            source_uri=existing.source_uri,
            format=existing.format,
            data_level=existing.data_level,
            parse_status=ParseStatus.PENDING,
            version=existing.version,
            meta={**base_meta, **user_meta, _INTERNAL_META: internal},
            effective_date=existing.effective_date,
            expiry_date=existing.expiry_date,
            created_by=existing.created_by,
            created_at=existing.created_at,
            file_id=existing.file_id,
            sha256=existing.sha256,
        )
        # 条件写：若 existing 被取到后行被删除，绝不重新插入（防复活）。
        if not self.store.update_document_if_exists(doc):
            raise ConflictError("文档已被删除，请重新提交接入")
        return doc.id

    def process(self, document_id: str) -> None:
        """从库重建上下文并完成解析/切片/索引；失败落状态后抛 IngestError。

        解析期间数据库行保持 prepare 时的旧业务字段与旧解析产物（不再把
        Loader 结果写回旧行），只有提交阶段才写 INDEXING/INDEXED，避免中断恢复
        后出现「旧切片 + 新标题」的混合视图。

        两阶段提交：
        - 解析+切片失败：重提恢复 attempt.base_status（通常 indexed），版本、
          标题、旧切片与旧解析产物保持不变；首次接入仍置 failed。错误写入
          error/error_type，attempt.status=failed，供状态查询与同步调用方判定。
        - 提交阶段（快照旧切片→删旧切片→写新索引）：版本 = base_version + 1，
          应用标题优先级后进入 committing。重提在删除旧切片前快照旧版本；提交
          任一步失败时先清理可能半写入的新切片，再用快照恢复旧版本，文档回到
          indexed + 基准版本/标题并记录 error（失败审计）。无法恢复（首次接入/
          旧版本无切片/行已删除）或恢复本身失败时置 failed，并 best-effort 清理
          该文档切片与统计，确保 failed 内容不再被问答端检索。
        - 所有「行已存在后」的写回（parsing/indexing/indexed/失败）均使用
          ``update_document_if_exists`` 条件写：在飞期间被绕过守卫直接删除时，
          任何阶段都不得把已删行复活；最终保存失败与提交失败（含行已删）都会
          清理本文档刚写入的切片。
        """
        pending = self.store.get_document(document_id)
        if pending is None:
            logger.warning("待接入文档不存在：%s", document_id)
            return

        # 提交失败回滚用的旧解析产物快照（仅内存引用，不额外落库）。
        base_artifacts = {
            key: pending.meta[key]
            for key in _PARSE_ARTIFACT_KEYS
            if key in pending.meta
        }
        internal, attempt = self._split_state(pending)
        if attempt is not None:
            attempt = dict(attempt)
            attempt["status"] = "parsing"
            internal["attempt"] = attempt

        # 必须在任何解析动作（含 loader.load）之前进入 parsing，供状态轮询观察。
        pending.parse_status = ParseStatus.PARSING
        pending.meta[_INTERNAL_META] = internal
        if not self.store.update_document_if_exists(pending):
            # 取到行之后、进入解析之前被删除：直接放弃，不得解析或重建行。
            logger.warning("接入前文档已被删除：%s", document_id)
            return

        # 旧解析产物只用于失败回滚展示，绝不喂回 Loader（避免复用旧正文）。
        loader_meta = {
            key: value
            for key, value in pending.meta.items()
            if key not in _PARSE_ARTIFACT_KEYS
            and key not in {_INTERNAL_META, "error", "error_type"}
        }
        file_record: StoredFile | None = None
        chunks = []
        audit: ChunkAudit | None = None

        try:
            if pending.file_id:
                if self.storage is None:
                    raise ValidationError("未配置文件存储后端")
                file_record = self.store.get_file(pending.file_id)
                if file_record is None:
                    raise NotFoundError(f"文件不存在：{pending.file_id}")
                if str(file_record.storage_backend) != str(self.storage.backend):
                    raise ProviderError(
                        f"文件 {pending.file_id} 的存储后端为 "
                        f"{file_record.storage_backend}，当前后端为 "
                        f"{self.storage.backend}；请切回原后端或重新上传文件"
                    )
                fmt = pending.format or filename_extension(file_record.original_name)
                loader = self._select_loader(fmt)
                with self.storage.materialize(
                    file_record.storage_key,
                    self._resolve_temp_dir(),
                    filename=file_record.original_name,
                ) as local_path:
                    with monitor.span("ingest.load", format=str(fmt or "")):
                        loaded = loader.load(local_path, meta=loader_meta)
            else:
                loader = self._select_loader(pending.format)
                with monitor.span("ingest.load", format=str(pending.format or "")):
                    loaded = loader.load(Path(pending.source_uri), meta=loader_meta)

            # 身份字段以库中 PENDING 行为准；解析结果只补充标题/正文/meta。
            loaded.id = pending.id
            loaded.version = pending.version
            loaded.created_at = pending.created_at
            loaded.corpus_id = pending.corpus_id
            loaded.data_level = pending.data_level
            loaded.created_by = pending.created_by
            loaded.effective_date = pending.effective_date
            loaded.expiry_date = pending.expiry_date
            loaded.source_uri = pending.source_uri
            loaded.format = pending.format
            loaded.file_id = pending.file_id
            loaded.sha256 = pending.sha256
            loaded.title, title_mode = self._resolve_title(
                pending, internal, attempt, loaded.title
            )
            if file_record is not None:
                # Local materialize 返回哈希名路径，MinIO 返回原始名下载副本；
                # 统一展示原始文件名，保证两种后端 doc.meta 一致。
                loaded.meta["filename"] = file_record.original_name
            loaded.meta[_INTERNAL_META] = internal
            # 解析结果只留在内存，不写回旧行：解析期间行保持 prepare 时的旧业务
            # 字段（标题/版本/旧产物），提交阶段才落 INDEXING/INDEXED。

            with monitor.span(
                "ingest.chunk", format=str(pending.format or "")
            ) as span:
                chunks = self.chunker.chunk(loaded, policy=self.policy)
                span.set_attribute("chunks", len(chunks))
            if not chunks:
                raise IngestError("未提取到可索引文本（可能为扫描件或空文档）")
            # P0-6：删除旧切片/写新索引之前先审计数值完整性与结构指标。
            # 数值缺失时抛 ChunkAuditError，重提旧版本切片保持不动。
            audit = audit_chunks(
                loaded,
                chunks,
                policy=self.policy or self.chunker.policy,
            )
            # 切片数随文档视图返回（管理端完成卡与文档详情需要）；
            # 同时列入 _PARSE_ARTIFACT_KEYS，重提时不会沿用旧值。
            loaded.meta["chunk_count"] = len(chunks)
            loaded.meta["chunk_audit"] = audit.as_dict()
            if not audit.numeric_multiset_ok:
                sample = (
                    f"（样例：{', '.join(audit.missing_numeric[:5])}）"
                    if audit.missing_numeric
                    else ""
                )
                raise ChunkAuditError(
                    "切片数值完整性校验失败：缺失 "
                    f"{audit.numeric_missing_count} 个数值{sample}"
                )
        except Exception as exc:  # noqa: BLE001 - 失败须落状态后统一抛 IngestError
            logger.exception("文档解析失败：%s", document_id)
            monitor.metrics.inc_counter(
                "finrag_ingest_total",
                labels=(("format", str(pending.format or "")), ("status", "failed")),
            )
            self._record_parse_failure(pending, internal, attempt, exc)
            raise IngestError(self._error_text(exc)) from exc

        # 重提提交会先删旧切片再写新切片：删除前先快照旧版本，任一提交步骤失败
        # 都以此恢复，避免瞬时 embedding/数据库错误让原本可检索的旧版本丢失。
        # 快照失败时索引尚未改动，只需回滚文档行（见 _record_commit_failure）。
        restore_chunks: list[Chunk] | None = None
        index_cleared = False
        try:
            base_version = pending.version
            if attempt is not None:
                base_version = int(attempt.get("base_version", pending.version))
                attempt["status"] = "committing"
                internal["attempt"] = attempt
                if self._base_status(attempt.get("base_status")) is ParseStatus.INDEXED:
                    restore_chunks = self._snapshot_document_chunks(loaded.id)
            loaded.version = base_version + 1 if attempt is not None else 1
            loaded.meta[_INTERNAL_META] = internal
            loaded.parse_status = ParseStatus.INDEXING
            # 条件写：解析期间被绕过守卫删除时放弃，且必须在删旧切片/写新索引之前退出。
            if not self.store.update_document_if_exists(loaded):
                raise IngestError("文档已被删除，放弃本次接入")

            with monitor.span("ingest.index", chunks=len(chunks)) as span:
                if attempt is not None:
                    index_cleared = True
                    self.indexer.delete_document(loaded.id)
                stats = self.indexer.upsert(chunks)
                self.store.save_index_stats(stats)
                span.set_attributes(
                    {
                        "doc_count": stats.doc_count,
                        "chunk_count": stats.chunk_count,
                    }
                )

            # 成功后才清除错误与 attempt，并固化本次实际生效的标题来源。
            internal.pop("attempt", None)
            internal.pop("explicit_title", None)
            internal["title_mode"] = title_mode
            current_auto = (
                attempt.get("auto_title")
                if attempt is not None
                else internal.get("auto_title")
            )
            if current_auto:
                internal["auto_title"] = current_auto
            loaded.meta.pop("error", None)
            loaded.meta.pop("error_type", None)
            loaded.meta[_INTERNAL_META] = internal
            loaded.parse_status = ParseStatus.INDEXED
            # 最终条件写：行已被删除时不复活，并尽力清理刚写入的切片。
            if not self.store.update_document_if_exists(loaded):
                try:
                    self.indexer.delete_document(
                        document_id, corpus_id=loaded.corpus_id
                    )
                except Exception:  # pragma: no cover - 尽力清理，失败不影响抛错
                    logger.exception("清理已删除文档的索引失败：%s", document_id)
                raise IngestError("文档已被删除，放弃本次接入")
        except Exception as exc:  # noqa: BLE001 - 提交失败须恢复或置 failed
            logger.exception("文档提交索引失败：%s", document_id)
            monitor.metrics.inc_counter(
                "finrag_ingest_total",
                labels=(("format", str(pending.format or "")), ("status", "failed")),
            )
            self._record_commit_failure(
                document_id,
                internal,
                exc,
                corpus_id=loaded.corpus_id,
                restore_chunks=restore_chunks,
                index_cleared=index_cleared,
                base_artifacts=base_artifacts,
            )
            raise IngestError(self._error_text(exc)) from exc
        monitor.metrics.inc_counter(
            "finrag_ingest_total",
            labels=(("format", str(pending.format or "")), ("status", "ok")),
        )

        if self._audit is not None:
            detail: dict[str, Any] = {
                "corpus_id": loaded.corpus_id,
                "title": loaded.title,
                "format": loaded.format,
                "version": loaded.version,
                "chunks": len(chunks),
                "data_level": loaded.data_level.value,
            }
            if file_record is not None:
                detail["file_id"] = file_record.id
                detail["sha256"] = file_record.sha256
            if audit is not None:
                detail["chunk_audit"] = audit.as_dict()
            try:
                self._audit.record(
                    user_id=loaded.created_by or "system",
                    action=AuditAction.DOC_UPLOAD,
                    resource=loaded.id,
                    detail=detail,
                )
            except Exception:  # pragma: no cover - 审计失败不回滚已完成的索引
                logger.exception("文档接入审计写入失败：%s", document_id)

    # ---- 状态辅助（供 runner 的同步/恢复路径复用）----

    def failure(self, document_id: str) -> tuple[str, str | None] | None:
        """返回本次接入的失败 (error, error_type)；无失败或文档不存在返回 None。

        包含两种情况：新文档失败（parse_status=failed），以及重提在解析阶段失败
        后回滚为 indexed 但 attempt.status=failed。
        """
        doc = self.store.get_document(document_id)
        if doc is None:
            return None
        internal, attempt = self._split_state(doc)
        attempt_failed = attempt is not None and attempt.get("status") == "failed"
        if doc.parse_status is not ParseStatus.FAILED and not attempt_failed:
            return None
        return (
            str(doc.meta.get("error") or "文档接入失败"),
            doc.meta.get("error_type"),
        )

    def resolve_interrupted(self, document_id: str, *, reason: str = "服务重启中断") -> str:
        """恢复重启前未完成的文档；返回 restored / failed / missing。

        - parsing 且 attempt.status 非 committing：恢复 base_status，旧版本、旧
          切片与旧解析产物不动（不清理索引），并记录中断错误和
          attempt.status=failed；同时防御性回滚标题（base_title）与标题来源
          （base_title_mode），兼容旧版本可能在解析期间已把新标题写入中间行的
          情况，避免「旧切片 + 新标题」。
        - parsing 但无 attempt（首次接入）或 indexing / attempt.status=committing：
          旧切片可能已删、新切片可能已写了一半，只能置 failed，并 best-effort
          清理该文档切片与统计，确保 failed 内容不可检索。
        - 两处写回均为条件写：get 之后行被删除时返回 missing，不复活已删行，
          failed 分支也不做清理（行已不在，无需为已删文档刷新索引）。
        """
        doc = self.store.get_document(document_id)
        if doc is None:
            return "missing"
        internal, attempt = self._split_state(doc)
        if (
            doc.parse_status is ParseStatus.PARSING
            and attempt is not None
            and attempt.get("status") != "committing"
        ):
            attempt = dict(attempt)
            attempt["status"] = "failed"
            internal["attempt"] = attempt
            base_title = attempt.get("base_title")
            if base_title:
                doc.title = str(base_title)
            base_title_mode = attempt.get("base_title_mode")
            if base_title_mode in {"explicit", "auto"}:
                internal["title_mode"] = base_title_mode
            doc.parse_status = self._base_status(attempt.get("base_status"))
            doc.meta["error"] = reason
            doc.meta["error_type"] = "IngestInterrupted"
            doc.meta[_INTERNAL_META] = internal
            if not self.store.update_document_if_exists(doc):
                return "missing"
            return "restored"

        if attempt is not None:
            attempt = dict(attempt)
            attempt["status"] = "failed"
            internal["attempt"] = attempt
        doc.parse_status = ParseStatus.FAILED
        doc.meta["error"] = reason
        doc.meta["error_type"] = "IngestInterrupted"
        doc.meta[_INTERNAL_META] = internal
        if not self.store.update_document_if_exists(doc):
            return "missing"
        # failed 内容不得可检索：清理中断时可能已写入（或残留）的切片与统计。
        try:
            self.indexer.delete_document(doc.id, corpus_id=doc.corpus_id)
        except Exception:  # pragma: no cover - 尽力清理，失败不阻断恢复流程
            logger.exception("清理中断文档的索引失败：%s", doc.id)
        return "failed"

    # ---- 内部工具 ----

    @staticmethod
    def _split_state(doc: Document) -> tuple[dict[str, Any], dict[str, Any] | None]:
        raw = doc.meta.get(_INTERNAL_META)
        internal = dict(raw) if isinstance(raw, dict) else {}
        attempt_raw = internal.get("attempt")
        attempt = dict(attempt_raw) if isinstance(attempt_raw, dict) else None
        return internal, attempt

    @staticmethod
    def _base_status(value: Any) -> ParseStatus:
        """重提基准状态只允许回到 indexed 或 failed，其余异常值按 failed 处理。"""
        try:
            status = ParseStatus(str(value))
        except ValueError:
            status = ParseStatus.FAILED
        return (
            status
            if status in {ParseStatus.INDEXED, ParseStatus.FAILED}
            else ParseStatus.FAILED
        )

    @staticmethod
    def _error_text(exc: Exception) -> str:
        return str(exc) or type(exc).__name__

    @staticmethod
    def _resolve_title(
        pending: Document,
        internal: dict[str, Any],
        attempt: dict[str, Any] | None,
        loader_title: str,
    ) -> tuple[str, str]:
        """标题优先级：本次显式 > 旧显式 > loader/auto；返回 (标题, 生效来源)。"""
        if attempt is not None:
            explicit = attempt.get("explicit_title")
            if explicit:
                return str(explicit), "explicit"
            base_title = attempt.get("base_title")
            if attempt.get("base_title_mode") == "explicit" and base_title:
                return str(base_title), "explicit"
            auto_title = attempt.get("auto_title") or internal.get("auto_title")
            if auto_title:
                return str(auto_title), "auto"
            return loader_title, "auto"
        if internal.get("title_mode") == "explicit":
            return pending.title, "explicit"
        if internal.get("auto_title"):
            return str(internal["auto_title"]), "auto"
        return loader_title, "auto"

    def _record_parse_failure(
        self,
        pending: Document,
        internal: dict[str, Any],
        attempt: dict[str, Any] | None,
        exc: Exception,
    ) -> None:
        """解析阶段失败：重提回滚基准状态与旧业务字段，旧切片不动。"""
        if attempt is not None:
            attempt["status"] = "failed"
            internal["attempt"] = attempt
            pending.parse_status = self._base_status(attempt.get("base_status"))
        else:
            pending.parse_status = ParseStatus.FAILED
        pending.meta["error"] = self._error_text(exc)
        pending.meta["error_type"] = type(exc).__name__
        pending.meta[_INTERNAL_META] = internal
        # 条件写：解析期间行已删除则静默跳过，失败写回不得复活已删行。
        self.store.update_document_if_exists(pending)

    def _snapshot_document_chunks(self, document_id: str) -> list[Chunk]:
        """读取文档当前版本切片，作为重提提交失败时的恢复快照。

        仅作内存快照、不写入任何持久化状态；SqliteStore 没有按文档读取切片的
        公开方法，只能全量读取后过滤（该开销只发生在重提提交前）。
        """
        return [
            chunk
            for chunk, _, _ in self.store.load_chunks()
            if chunk.doc_id == document_id
        ]

    def _record_commit_failure(
        self,
        document_id: str,
        internal: dict[str, Any],
        exc: Exception,
        *,
        corpus_id: str | None = None,
        restore_chunks: list[Chunk] | None = None,
        index_cleared: bool = False,
        base_artifacts: dict[str, Any] | None = None,
    ) -> None:
        """提交阶段失败：优先恢复旧版本；无法恢复时置 failed 并清理切片。

        重提（base_status=indexed）在删旧切片前已快照 ``restore_chunks``。
        失败时：索引尚未改动 → 只回滚文档行；已删旧切片且有快照 → 先删除可能
        半写入的新切片（DB/内存/统计），再用快照 ``indexer.upsert`` 重建旧版本
        （含重新生成向量）。恢复成功后文档回到 indexed + 基准版本/标题，仅记录
        error/error_type 与 attempt.status=failed 作为失败审计。

        无法恢复（首次接入、旧版本无切片、行已删除）或恢复本身失败时置 failed，
        并 best-effort 清理该文档切片与统计，确保 failed 内容不可检索；恢复失败
        额外写 meta.restore_error 并记 error 日志，不得静默。行已删时不复活
        （条件写返回 False 只跳过置 failed，清理照常执行）。
        """
        doc = self.store.get_document(document_id)
        attempt = internal.get("attempt")
        attempt = dict(attempt) if isinstance(attempt, dict) else None
        if attempt is not None:
            attempt["status"] = "failed"
            internal["attempt"] = attempt

        base_indexed = (
            doc is not None
            and attempt is not None
            and self._base_status(attempt.get("base_status")) is ParseStatus.INDEXED
        )
        restored = False
        restore_error: Exception | None = None
        if base_indexed and not index_cleared:
            # 提交在删旧切片前失败：旧索引完好，只需回滚文档行。
            restored = True
        elif base_indexed and restore_chunks:
            if doc is not None and attempt is not None:
                # 必须先回退文档行再写回旧快照：索引器在
                # replace_document_chunks 内读取当前行版本作为 chunk.doc_version，
                # 顺序反了会把旧切片标成失败的新版本，分布式查询侧按版本过滤
                # 时会全部丢弃，文档显示 indexed 却不可检索。
                doc.parse_status = ParseStatus.INDEXED
                doc.version = int(attempt.get("base_version", doc.version))
                doc.meta[_INTERNAL_META] = internal
                if base_artifacts is not None:
                    for key in _PARSE_ARTIFACT_KEYS:
                        if key in base_artifacts:
                            doc.meta[key] = base_artifacts[key]
                        else:
                            doc.meta.pop(key, None)
                if not self.store.update_document_if_exists(doc):
                    self._cleanup_failed_index(
                        document_id, corpus_id or doc.corpus_id
                    )
                    return
            try:
                # 删除半写入的新切片（含内存与统计），再重建快照旧版本。
                self.indexer.delete_document(document_id)
                self.indexer.upsert(restore_chunks)
                restored = True
            except Exception as restore_exc:  # noqa: BLE001 - 恢复失败须显式落状态
                restore_error = restore_exc
                logger.exception(
                    "恢复旧版本索引失败，文档将置 failed：%s", document_id
                )

        if restored and doc is not None and attempt is not None:
            doc.parse_status = ParseStatus.INDEXED
            doc.version = int(attempt.get("base_version", doc.version))
            base_title = attempt.get("base_title")
            if base_title:
                doc.title = str(base_title)
            base_title_mode = attempt.get("base_title_mode")
            if base_title_mode in {"explicit", "auto"}:
                internal["title_mode"] = base_title_mode
            doc.meta["error"] = self._error_text(exc)
            doc.meta["error_type"] = type(exc).__name__
            doc.meta.pop("restore_error", None)
            doc.meta[_INTERNAL_META] = internal
            # 条件写：恢复期间行被删除时清理刚恢复的切片，不复活已删行。
            if not self.store.update_document_if_exists(doc):
                self._cleanup_failed_index(document_id, corpus_id or doc.corpus_id)
            return

        if doc is not None:
            doc.parse_status = ParseStatus.FAILED
            error_text = self._error_text(exc)
            if restore_error is not None:
                # 恢复失败必须可见：状态 + meta + error 日志，不得静默降级。
                doc.meta["restore_error"] = self._error_text(restore_error)
                error_text = (
                    f"{error_text}；旧版本恢复失败：{self._error_text(restore_error)}"
                )
            doc.meta["error"] = error_text
            doc.meta["error_type"] = type(exc).__name__
            doc.meta[_INTERNAL_META] = internal
            # 条件写：get 之后行被删除时返回 False，绝不重新插入。
            self.store.update_document_if_exists(doc)
        # failed 内容不得可检索：无论行是否存在都 best-effort 清理切片与统计。
        self._cleanup_failed_index(
            document_id,
            corpus_id or (doc.corpus_id if doc is not None else None),
        )

    def _cleanup_failed_index(
        self, document_id: str, corpus_id: str | None = None
    ) -> None:
        """best-effort 清理失败文档的切片与统计；清理失败只记日志不抛出。"""
        try:
            self.indexer.delete_document(document_id, corpus_id=corpus_id)
        except Exception:  # pragma: no cover - 尽力清理，失败不影响抛错
            logger.exception("清理提交失败文档的索引失败：%s", document_id)

    def raise_if_failed(self, document_id: str) -> None:
        """文档在本次接入中失败时抛 IngestError（同步调用方复用）。"""
        failure = self.failure(document_id)
        if failure is None:
            return
        error, error_type = failure
        if error_type == "IngestError":
            raise IngestError(error)
        raise IngestError(f"文档接入失败：{error}")

    def _select_loader(self, fmt: str) -> Loader:
        loader = self.loaders.loader_for(fmt)
        # 可选预检：显式不支持的格式（如 OFD）在登记前拒绝，避免留下 PENDING 行。
        preflight = getattr(loader, "preflight", None)
        if callable(preflight):
            preflight()
        return loader

    def _resolve_temp_dir(self) -> Path:
        if self.temp_dir is not None:
            return self.temp_dir
        db_path = Path(self.store.db_path)
        parent = db_path.parent if str(db_path.parent) not in {"", "."} else Path("data")
        return parent / "tmp"
