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

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.exceptions import (
    ConflictError,
    IngestError,
    NotFoundError,
    ProviderError,
    ValidationError,
)
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.formats import filename_extension
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.core.protocols import AuditLogger, Indexer, Loader, StorageProvider
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.types import (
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
    }
)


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
            self.store.save_document(doc)
            return doc.id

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
        - 提交阶段（删旧切片→写新索引）：版本 = base_version + 1，应用标题优先级
          后进入 committing；此阶段失败只能置 failed，并 best-effort 清理该文档
          可能已写入的切片与统计，确保 failed 内容不再被问答端检索。
        - 所有「行已存在后」的写回（parsing/indexing/indexed/失败）均使用
          ``update_document_if_exists`` 条件写：在飞期间被绕过守卫直接删除时，
          任何阶段都不得把已删行复活；最终保存失败与提交失败（含行已删）都会
          清理本文档刚写入的切片。
        """
        pending = self.store.get_document(document_id)
        if pending is None:
            logger.warning("待接入文档不存在：%s", document_id)
            return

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
                    loaded = loader.load(local_path, meta=loader_meta)
            else:
                loader = self._select_loader(pending.format)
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

            chunks = self.chunker.chunk(loaded, policy=self.policy)
            if not chunks:
                raise IngestError("未提取到可索引文本（可能为扫描件或空文档）")
            # 切片数随文档视图返回（管理端完成卡与文档详情需要）；
            # 同时列入 _PARSE_ARTIFACT_KEYS，重提时不会沿用旧值。
            loaded.meta["chunk_count"] = len(chunks)
        except Exception as exc:  # noqa: BLE001 - 失败须落状态后统一抛 IngestError
            logger.exception("文档解析失败：%s", document_id)
            self._record_parse_failure(pending, internal, attempt, exc)
            raise IngestError(self._error_text(exc)) from exc

        try:
            base_version = pending.version
            if attempt is not None:
                base_version = int(attempt.get("base_version", pending.version))
                attempt["status"] = "committing"
                internal["attempt"] = attempt
            loaded.version = base_version + 1 if attempt is not None else 1
            loaded.meta[_INTERNAL_META] = internal
            loaded.parse_status = ParseStatus.INDEXING
            # 条件写：解析期间被绕过守卫删除时放弃，且必须在删旧切片/写新索引之前退出。
            if not self.store.update_document_if_exists(loaded):
                raise IngestError("文档已被删除，放弃本次接入")

            if attempt is not None:
                self.indexer.delete_document(loaded.id)
            stats = self.indexer.upsert(chunks)
            self.store.save_index_stats(stats)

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
        except Exception as exc:  # noqa: BLE001 - 提交失败只能置 failed
            logger.exception("文档提交索引失败：%s", document_id)
            self._record_commit_failure(
                document_id, internal, exc, corpus_id=loaded.corpus_id
            )
            raise IngestError(self._error_text(exc)) from exc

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

    def _record_commit_failure(
        self,
        document_id: str,
        internal: dict[str, Any],
        exc: Exception,
        *,
        corpus_id: str | None = None,
    ) -> None:
        """提交阶段失败：行尽力置 failed，并清理该文档可能已写入的切片。

        提交阶段已删旧切片且可能已写入部分新切片；无论行是否存在都 best-effort
        调用 ``indexer.delete_document``，确保 failed 内容不再被检索、统计归零。
        行已删时不复活（条件写返回 False 只跳过置 failed，清理照常执行）。
        """
        doc = self.store.get_document(document_id)
        if doc is not None:
            attempt = internal.get("attempt")
            if isinstance(attempt, dict):
                attempt["status"] = "failed"
                internal["attempt"] = attempt
            doc.parse_status = ParseStatus.FAILED
            doc.meta["error"] = self._error_text(exc)
            doc.meta["error_type"] = type(exc).__name__
            doc.meta[_INTERNAL_META] = internal
            # 条件写：get 之后行被删除时返回 False，绝不重新插入。
            self.store.update_document_if_exists(doc)
        try:
            self.indexer.delete_document(
                document_id,
                corpus_id=corpus_id or (doc.corpus_id if doc is not None else None),
            )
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
