"""PostgreSQL 存储适配器（T2a，R3 §5.3）：与 SqliteStore 语义对等。

psycopg3 同步连接池（解除 SqliteStore 的单连接 RLock 串行），每次操作从池
取连接，事务边界由 ``pool.connection()`` 上下文管理（成功提交、异常回滚）。

schema 由 Alembic 管理（``alembic upgrade head``）；本类初始化仅做存在性
校验与链头锚点兜底，不做 DDL。审计哈希链与 SQLite 共用
``core.security.audit_chain``（字节级一致）：

- ``audit_events.seq`` 为显式单调 IDENTITY，链尾读取 + 插入 + 链头更新在
  同一事务内以 ``pg_advisory_xact_lock`` 串行，防并发分叉；
- detail/meta/citations 等一律 TEXT 存 JSON 原文（不用 JSONB，避免键序
  规范化破坏哈希），读写使用与 SQLite 相同的 ``json.dumps(ensure_ascii=False)``。

T2b 扩展面（不纳入共享角色协议）：
- ``replace_document_chunks``：单事务 delete+insert（可选语料级 advisory
  lock，互斥并发 version+1 重接入）；
- ``get_chunks_by_ids``：按 id 回源切片，附带写入时的 ``doc_version``
  快照，支撑「查询侧按 doc version 过滤旧版本」的幂等补偿。

向量不落 PG（无 vectors 表，方案 §6：T2b 由 Qdrant 承担）。为保持
HybridIndex（T2b 前不动检索层）可装配，``save_vectors`` 为显式 no-op、
``load_vectors`` 恒空：postgres 模式下进程内向量检索仅在本次运行内有效，
重启后向量路径为空直至 T2b 离线重接入——这是诚实的中间态，非静默降级。
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
import zlib
from collections.abc import Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from psycopg import Error as PsycopgError
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from finrag_saturn.core.exceptions import NotFoundError, ProviderError
from finrag_saturn.core.security.audit_chain import (
    audit_hash,
    parse_audit_detail,
)
from finrag_saturn.types import (
    AuditEvent,
    AuthSession,
    ChatMessage,
    Chunk,
    Citation,
    DataLevel,
    Document,
    IndexStats,
    ParseStatus,
    PermissionGrant,
    Session,
    StoredFile,
    User,
)

logger = logging.getLogger(__name__)

# 审计链串行锁键：全局常量，跨进程/跨连接一致。
_AUDIT_CHAIN_LOCK_KEY = int.from_bytes(b"FRAG", "big")
# 语料级切片替换锁键基址：与 audit 键同命名空间但数值独立。
_CHUNK_CORPUS_LOCK_BASE = int.from_bytes(b"CHNK", "big")
# 全量重建锁：rebuild 持会话级排他锁，所有切片写事务取同一 key 的事务级锁。
_INDEX_REBUILD_LOCK_KEY = int.from_bytes(b"IDXR", "big")

_SCHEMA_TABLES = (
    "documents",
    "files",
    "chunks",
    "index_state",
    "sessions",
    "messages",
    "users",
    "password_history",
    "auth_sessions",
    "grants",
    "audit_events",
    "audit_chain_head",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def redact_dsn(dsn: str) -> str:
    """DSN 脱敏（错误信息/报告绝不回显口令）。"""
    try:
        parsed = urlparse(dsn)
    except ValueError:
        return "<invalid-dsn>"
    if parsed.password:
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{parsed.username}@{host}{port}{parsed.path}"
    return dsn


class PgStore:
    """PersistentStore 全角色的 PostgreSQL 实现（psycopg3 连接池）。"""

    def __init__(
        self,
        dsn: str,
        *,
        pool_min: int = 2,
        pool_max: int = 10,
        open_timeout: float = 30.0,
    ) -> None:
        if not dsn:
            raise ProviderError("PgStore 需要 DSN（FINRAG_PG_DSN）")
        self.dsn = dsn
        # 兼容 ingest_service._resolve_temp_dir 的 db_path 探测：返回脱敏标签。
        # bootstrap 总是显式传入 temp_dir，该回退路径正常不触发。
        self.db_path = f"pg:{redact_dsn(dsn)}"
        self._pool_min = pool_min
        self._pool_max = pool_max
        try:
            self._pool = ConnectionPool(
                conninfo=dsn,
                min_size=pool_min,
                max_size=pool_max,
                open=False,
                kwargs={"row_factory": dict_row},
                name="finrag-pg-store",
            )
            # fail-closed：池就绪失败即抛错，绝不静默降级 sqlite。
            self._pool.open(wait=True, timeout=open_timeout)
        except (PoolTimeout, PsycopgError) as exc:
            raise ProviderError(
                f"PG 连接池初始化失败（fail-closed）：{redact_dsn(dsn)} {exc}"
            ) from exc
        self._vectors_noop_warned = False
        self._noop_lock = threading.Lock()
        self._ensure_schema()
        self._ensure_chain_head()

    # ---- 连接与事务底座 ----

    @property
    def pool(self) -> ConnectionPool:
        """只读访问池（测试/ETL 校验用）。"""
        return self._pool

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def index_rebuild_lock(self):
        """跨进程全量重建排他锁（会话级 advisory lock）。

        rebuild 全程持锁：切片写入事务在 ``replace_document_chunks`` /
        ``delete_chunks`` 内取同一 key 的事务级锁并等待，确保重建快照与
        引擎写入之间不会插入/丢失 worker 的提交。锁绑定专用连接，退出时
        显式释放；连接异常断开时由会话关闭自动释放。
        """
        with self._pool.connection() as conn:
            conn.execute(
                "SELECT pg_advisory_lock(%s)", (_INDEX_REBUILD_LOCK_KEY,)
            )
            try:
                yield
            finally:
                try:
                    conn.execute(
                        "SELECT pg_advisory_unlock(%s)",
                        (_INDEX_REBUILD_LOCK_KEY,),
                    )
                except PsycopgError:  # pragma: no cover - 连接断开时自动释放
                    logger.warning("释放重建 advisory lock 失败", exc_info=True)

    def _ensure_schema(self) -> None:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public'"
            ).fetchall()
        present = {row["table_name"] for row in rows}
        missing = [name for name in _SCHEMA_TABLES if name not in present]
        if missing:
            raise ProviderError(
                "PG 库缺少 T2a 基线表：" + "、".join(missing)
                + "；请先执行 alembic upgrade head（工作树根目录）"
            )

    def _ensure_chain_head(self) -> None:
        """链头锚点兜底：仅在缺失时建立（与 SqliteStore 回填语义一致）。"""
        with self._pool.connection() as conn:
            conn.execute(
                "INSERT INTO audit_chain_head (id, last_seq, last_hash) "
                "VALUES (1, 0, '') ON CONFLICT (id) DO NOTHING"
            )

    def _query(self, sql: str, params: Sequence[object] = ()) -> list[dict[str, Any]]:
        with self._pool.connection() as conn:
            try:
                return conn.execute(sql, params).fetchall()
            except PsycopgError as exc:
                raise ProviderError(f"PG 查询失败：{exc}") from exc

    def _execute(self, sql: str, params: Sequence[object] = ()) -> int:
        """单语句写事务；返回受影响行数。"""
        with self._pool.connection() as conn:
            try:
                cur = conn.execute(sql, params)
                return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            except PsycopgError as exc:
                raise ProviderError(f"PG 操作失败：{exc}") from exc

    # ---- 文档元数据（F-09）----

    def save_document(self, doc: Document) -> None:
        doc.created_at = doc.created_at or _now_iso()
        self._execute(
            """INSERT INTO documents
               (id, corpus_id, title, source_uri, format, data_level, parse_status,
                version, meta, effective_date, expiry_date, created_by, created_at,
                file_id, sha256)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT(id) DO UPDATE SET
                 corpus_id=excluded.corpus_id, title=excluded.title,
                 source_uri=excluded.source_uri, format=excluded.format,
                 data_level=excluded.data_level, parse_status=excluded.parse_status,
                 version=excluded.version, meta=excluded.meta,
                 effective_date=excluded.effective_date, expiry_date=excluded.expiry_date,
                 created_by=excluded.created_by, file_id=excluded.file_id,
                 sha256=excluded.sha256""",
            (
                doc.id,
                doc.corpus_id,
                doc.title,
                doc.source_uri,
                doc.format,
                doc.data_level.value,
                doc.parse_status.value,
                doc.version,
                _dumps(doc.meta),
                doc.effective_date,
                doc.expiry_date,
                doc.created_by,
                doc.created_at,
                doc.file_id,
                doc.sha256,
            ),
        )

    def update_document_dates(
        self,
        document_id: str,
        *,
        effective_date: str | None,
        expiry_date: str | None,
    ) -> bool:
        """只更新日期列（不触碰 version/status/meta），不存在返回 False。"""
        return bool(
            self._execute(
                "UPDATE documents SET effective_date=%s, expiry_date=%s "
                "WHERE id=%s",
                (effective_date, expiry_date, document_id),
            )
        )

    def update_document_if_exists(self, doc: Document) -> bool:
        """仅更新已存在文档行；不存在返回 False，绝不插入（防已删文档复活）。"""
        return (
            self._execute(
                """UPDATE documents SET
                     corpus_id=%s, title=%s, source_uri=%s, format=%s, data_level=%s,
                     parse_status=%s, version=%s, meta=%s, effective_date=%s,
                     expiry_date=%s, created_by=%s, file_id=%s, sha256=%s
                   WHERE id=%s""",
                (
                    doc.corpus_id,
                    doc.title,
                    doc.source_uri,
                    doc.format,
                    doc.data_level.value,
                    doc.parse_status.value,
                    doc.version,
                    _dumps(doc.meta),
                    doc.effective_date,
                    doc.expiry_date,
                    doc.created_by,
                    doc.file_id,
                    doc.sha256,
                    doc.id,
                ),
            )
            > 0
        )

    @staticmethod
    def _row_to_document(row: dict[str, Any]) -> Document:
        return Document(
            id=row["id"],
            corpus_id=row["corpus_id"],
            title=row["title"],
            source_uri=row["source_uri"],
            format=row["format"],
            data_level=DataLevel(row["data_level"]),
            parse_status=ParseStatus(row["parse_status"]),
            version=row["version"],
            meta=json.loads(row["meta"] or "{}"),
            effective_date=row["effective_date"],
            expiry_date=row["expiry_date"],
            created_by=row["created_by"],
            created_at=row["created_at"],
            file_id=row["file_id"],
            sha256=row["sha256"],
        )

    def get_document(self, document_id: str) -> Document | None:
        rows = self._query("SELECT * FROM documents WHERE id = %s", (document_id,))
        return self._row_to_document(rows[0]) if rows else None

    def find_document_by_source(self, corpus_id: str, source_uri: str) -> Document | None:
        rows = self._query(
            "SELECT * FROM documents WHERE corpus_id = %s AND source_uri = %s "
            "ORDER BY version DESC LIMIT 1",
            (corpus_id, source_uri),
        )
        return self._row_to_document(rows[0]) if rows else None

    def list_documents(self, *, corpus_id: str | None = None) -> list[Document]:
        if corpus_id:
            rows = self._query(
                "SELECT * FROM documents WHERE corpus_id = %s ORDER BY created_at DESC",
                (corpus_id,),
            )
        else:
            rows = self._query("SELECT * FROM documents ORDER BY created_at DESC")
        return [self._row_to_document(r) for r in rows]

    def delete_document(self, document_id: str) -> None:
        if self.get_document(document_id) is None:
            raise NotFoundError(f"文档不存在：{document_id}")
        self._execute("DELETE FROM documents WHERE id = %s", (document_id,))

    def delete_document_if_terminal(self, document_id: str) -> bool:
        """仅 indexed/failed 可删；单语句完成状态判断 + 删除（原子裁决）。"""
        return (
            self._execute(
                "DELETE FROM documents WHERE id = %s "
                "AND parse_status IN ('indexed','failed')",
                (document_id,),
            )
            > 0
        )

    def update_parse_status(
        self,
        document_id: str,
        status: str | ParseStatus,
        *,
        error: str | None = None,
        error_type: str | None = None,
    ) -> None:
        value = status.value if isinstance(status, ParseStatus) else status
        with self._pool.connection() as conn:
            try:
                rows = conn.execute(
                    "SELECT meta FROM documents WHERE id = %s FOR UPDATE",
                    (document_id,),
                ).fetchall()
                if not rows:
                    raise NotFoundError(f"文档不存在：{document_id}")
                meta = json.loads(rows[0]["meta"] or "{}")
                if error is not None:
                    meta["error"] = error
                if error_type is not None:
                    meta["error_type"] = error_type
                conn.execute(
                    "UPDATE documents SET parse_status = %s, meta = %s WHERE id = %s",
                    (value, _dumps(meta), document_id),
                )
            except PsycopgError as exc:
                raise ProviderError(f"PG 操作失败：{exc}") from exc

    # ---- 文件存储记录 ----

    def save_file(self, record: StoredFile) -> bool:
        """按 (sha256, backend) 去重插入；返回是否真正新建了记录。"""
        record.created_at = record.created_at or _now_iso()
        return (
            self._execute(
                """INSERT INTO files
                   (id, sha256, storage_backend, storage_key, original_name,
                    content_type, size_bytes, created_by, created_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (sha256, storage_backend) DO NOTHING""",
                (
                    record.id,
                    record.sha256,
                    record.storage_backend,
                    record.storage_key,
                    record.original_name,
                    record.content_type,
                    record.size_bytes,
                    record.created_by,
                    record.created_at,
                ),
            )
            > 0
        )

    @staticmethod
    def _row_to_file(row: dict[str, Any]) -> StoredFile:
        return StoredFile(
            id=row["id"],
            sha256=row["sha256"],
            storage_backend=row["storage_backend"],
            storage_key=row["storage_key"],
            original_name=row["original_name"],
            content_type=row["content_type"],
            size_bytes=row["size_bytes"],
            created_by=row["created_by"],
            created_at=row["created_at"],
        )

    def get_file(self, file_id: str) -> StoredFile | None:
        rows = self._query("SELECT * FROM files WHERE id = %s", (file_id,))
        return self._row_to_file(rows[0]) if rows else None

    def get_file_by_sha(self, sha256: str, backend: str) -> StoredFile | None:
        rows = self._query(
            "SELECT * FROM files WHERE sha256 = %s AND storage_backend = %s",
            (sha256, backend),
        )
        return self._row_to_file(rows[0]) if rows else None

    def delete_file(self, file_id: str) -> None:
        self._execute("DELETE FROM files WHERE id = %s", (file_id,))

    def count_documents_by_file(self, file_id: str) -> int:
        rows = self._query(
            "SELECT COUNT(*) AS n FROM documents WHERE file_id = %s", (file_id,)
        )
        return int(rows[0]["n"])

    # ---- 切片与索引状态（F-03；PG 不存向量）----

    def _chunk_row(self, chunk: Chunk, corpus_id: str, data_level: str, doc_version: int) -> tuple:
        return (
            chunk.id,
            chunk.doc_id,
            corpus_id,
            data_level,
            chunk.seq,
            chunk.text,
            chunk.page,
            chunk.section,
            _dumps(chunk.anchor),
            bool(chunk.is_table),
            chunk.vector_ref,
            doc_version,
        )

    _CHUNK_UPSERT = """INSERT INTO chunks
           (id, doc_id, corpus_id, data_level, seq, text, page, section,
            anchor, is_table, vector_ref, doc_version)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT(id) DO UPDATE SET
             doc_id=excluded.doc_id, corpus_id=excluded.corpus_id,
             data_level=excluded.data_level, seq=excluded.seq, text=excluded.text,
             page=excluded.page, section=excluded.section, anchor=excluded.anchor,
             is_table=excluded.is_table, vector_ref=excluded.vector_ref,
             doc_version=excluded.doc_version"""

    def save_chunks(
        self,
        chunks: Sequence[Chunk],
        *,
        corpus_id: str,
        data_level: str,
    ) -> None:
        if not chunks:
            return
        rows = [self._chunk_row(c, corpus_id, data_level, 1) for c in chunks]
        with self._pool.connection() as conn:
            try:
                conn.cursor().executemany(self._CHUNK_UPSERT, rows)
            except PsycopgError as exc:
                raise ProviderError(f"切片写入失败：{exc}") from exc

    def replace_document_chunks(
        self,
        document_id: str,
        chunks: Sequence[Chunk],
        *,
        corpus_id: str,
        data_level: str,
        doc_version: int | None = None,
        advisory_lock: bool = True,
    ) -> list[str]:
        """T2b：单事务替换文档全部切片（delete + insert），返回被删旧 id。

        语料级 ``pg_advisory_xact_lock`` 互斥同一语料上的并发重接入
        （version+1 原子性，方案 §6）。``doc_version`` 缺省取文档当前 version
        并快照到每个切片行，供查询侧过滤补偿窗口内的旧版本。
        """
        with self._pool.connection() as conn:
            try:
                # 先等全量重建释放会话锁，再进入语料级互斥：否则 rebuild 的
                # 快照/重建会与本次 PG 提交后的引擎写入交错，造成引擎缺写。
                conn.execute(
                    "SELECT pg_advisory_xact_lock(%s)",
                    (_INDEX_REBUILD_LOCK_KEY,),
                )
                if advisory_lock:
                    # 双 int4 形参：crc32 截断到 int4 正区间（跨进程确定一致）。
                    key = zlib.crc32(corpus_id.encode("utf-8")) & 0x7FFFFFFF
                    conn.execute(
                        "SELECT pg_advisory_xact_lock(%s, %s)",
                        (_CHUNK_CORPUS_LOCK_BASE, key),
                    )
                if doc_version is None:
                    row = conn.execute(
                        "SELECT version FROM documents WHERE id = %s", (document_id,)
                    ).fetchone()
                    if row is None:
                        raise NotFoundError(f"文档不存在：{document_id}")
                    doc_version = int(row["version"])
                old_rows = conn.execute(
                    "SELECT id FROM chunks WHERE doc_id = %s", (document_id,)
                ).fetchall()
                old_ids = [r["id"] for r in old_rows]
                if old_ids:
                    conn.execute("DELETE FROM chunks WHERE doc_id = %s", (document_id,))
                if chunks:
                    conn.cursor().executemany(
                        self._CHUNK_UPSERT,
                        [self._chunk_row(c, corpus_id, data_level, doc_version) for c in chunks],
                    )
                return old_ids
            except PsycopgError as exc:
                raise ProviderError(f"切片替换失败：{exc}") from exc

    def _row_to_chunk(self, row: dict[str, Any]) -> Chunk:
        return Chunk(
            id=row["id"],
            doc_id=row["doc_id"],
            seq=row["seq"],
            text=row["text"],
            page=row["page"],
            section=row["section"],
            anchor=json.loads(row["anchor"] or "{}"),
            vector_ref=row["vector_ref"],
            is_table=bool(row["is_table"]),
        )

    def get_chunk(self, chunk_id: str) -> tuple[Chunk, str, str] | None:
        """按 id 取单个切片（原文预览）；不存在返回 None。"""
        rows = self._query("SELECT * FROM chunks WHERE id = %s", (chunk_id,))
        if not rows:
            return None
        row = rows[0]
        return (
            self._row_to_chunk(row),
            row["corpus_id"],
            row["data_level"],
        )

    def list_chunks(
        self, document_id: str, *, limit: int = 20, offset: int = 0
    ) -> list[Chunk]:
        """管理端切片审计：按文档分页读取切片（不含向量）。"""
        rows = self._query(
            "SELECT * FROM chunks WHERE doc_id = %s ORDER BY seq LIMIT %s OFFSET %s",
            (document_id, max(1, min(limit, 200)), max(0, offset)),
        )
        return [self._row_to_chunk(row) for row in rows]

    def load_chunks(self) -> list[tuple[Chunk, str, str]]:
        rows = self._query("SELECT * FROM chunks ORDER BY doc_id, seq")
        return [
            (self._row_to_chunk(row), row["corpus_id"], row["data_level"])
            for row in rows
        ]

    def get_chunks_by_ids(self, ids: Sequence[str]) -> list[tuple[Chunk, str, str, int]]:
        """T2b：按 id 回源切片，返回 (chunk, corpus_id, data_level, doc_version)。

        doc_version 为该批切片写入时的文档版本快照；补偿窗口内查询侧可据此
        过滤旧版本切片（documents.version 已 bump 时 doc_version 不同的行）。
        """
        if not ids:
            return []
        rows = self._query(
            "SELECT * FROM chunks WHERE id = ANY(%s) ORDER BY doc_id, seq",
            (list(ids),),
        )
        return [
            (
                self._row_to_chunk(row),
                row["corpus_id"],
                row["data_level"],
                int(row["doc_version"]),
            )
            for row in rows
        ]

    def delete_chunks(self, document_id: str) -> list[str]:
        with self._pool.connection() as conn:
            try:
                # 与重建互斥：重建快照期间不得删切片，否则引擎会写回已删文档。
                conn.execute(
                    "SELECT pg_advisory_xact_lock(%s)",
                    (_INDEX_REBUILD_LOCK_KEY,),
                )
                rows = conn.execute(
                    "SELECT id FROM chunks WHERE doc_id = %s", (document_id,)
                ).fetchall()
                chunk_ids = [r["id"] for r in rows]
                if chunk_ids:
                    conn.execute("DELETE FROM chunks WHERE doc_id = %s", (document_id,))
                return chunk_ids
            except PsycopgError as exc:
                raise ProviderError(f"切片删除失败：{exc}") from exc

    def save_vectors(self, vectors: dict[str, Sequence[float]]) -> None:
        """显式 no-op：PG 不落向量（T2b 由 Qdrant 承担，见模块 docstring）。"""
        with self._noop_lock:
            if not self._vectors_noop_warned:
                self._vectors_noop_warned = True
                logger.warning(
                    "PgStore.save_vectors 为 no-op：postgres 模式下向量不持久化，"
                    "重启后向量检索为空，直至 T2b（Qdrant）全量重接入"
                )

    def load_vectors(self) -> dict[str, list[float]]:
        return {}

    # ---- 索引状态（F-03）----

    def save_index_stats(self, stats: IndexStats) -> None:
        self._execute(
            """INSERT INTO index_state
               (corpus_id, doc_count, chunk_count, phase, updated_at)
               VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT(corpus_id) DO UPDATE SET
                 doc_count=excluded.doc_count, chunk_count=excluded.chunk_count,
                 phase=excluded.phase, updated_at=excluded.updated_at""",
            (
                stats.corpus_id,
                stats.doc_count,
                stats.chunk_count,
                stats.phase,
                stats.updated_at or _now_iso(),
            ),
        )

    @staticmethod
    def _row_to_stats(row: dict[str, Any]) -> IndexStats:
        return IndexStats(
            corpus_id=row["corpus_id"],
            doc_count=row["doc_count"],
            chunk_count=row["chunk_count"],
            phase=row["phase"],
            updated_at=row["updated_at"],
        )

    def index_stats(self, corpus_id: str) -> IndexStats | None:
        rows = self._query("SELECT * FROM index_state WHERE corpus_id = %s", (corpus_id,))
        return self._row_to_stats(rows[0]) if rows else None

    def list_index_stats(self) -> list[IndexStats]:
        return [self._row_to_stats(r) for r in self._query("SELECT * FROM index_state")]

    def count_documents(self, corpus_id: str | None = None) -> int:
        if corpus_id:
            rows = self._query(
                "SELECT COUNT(*) AS n FROM documents WHERE corpus_id = %s", (corpus_id,)
            )
        else:
            rows = self._query("SELECT COUNT(*) AS n FROM documents")
        return int(rows[0]["n"])

    def count_indexed_documents(self, corpus_id: str | None = None) -> int:
        """索引口径文档数：只统计已产生切片（已入索引）的文档。

        与 SqliteStore 同一语义（e2e IDX-04）：登记但解析失败的文档无
        切片行，不计入 /index/stats 与 rebuild 响应。
        """
        if corpus_id:
            rows = self._query(
                "SELECT COUNT(DISTINCT doc_id) AS n FROM chunks WHERE corpus_id = %s",
                (corpus_id,),
            )
        else:
            rows = self._query("SELECT COUNT(DISTINCT doc_id) AS n FROM chunks")
        return int(rows[0]["n"])

    def count_chunks(self, corpus_id: str | None = None) -> int:
        if corpus_id:
            rows = self._query(
                "SELECT COUNT(*) AS n FROM chunks WHERE corpus_id = %s", (corpus_id,)
            )
        else:
            rows = self._query("SELECT COUNT(*) AS n FROM chunks")
        return int(rows[0]["n"])

    # ---- 会话（F-07）----

    def create(self, user_id: str, *, title: str = "") -> str:
        session_id = uuid.uuid4().hex
        self._execute(
            "INSERT INTO sessions (id, user_id, title, created_at) VALUES (%s,%s,%s,%s)",
            (session_id, user_id, title, _now_iso()),
        )
        return session_id

    @staticmethod
    def _row_to_session(row: dict[str, Any]) -> Session:
        return Session(
            id=row["id"],
            user_id=row["user_id"],
            title=row["title"],
            created_at=row["created_at"],
        )

    def get_session(self, session_id: str) -> Session | None:
        rows = self._query("SELECT * FROM sessions WHERE id = %s", (session_id,))
        return self._row_to_session(rows[0]) if rows else None

    def list_sessions(self, user_id: str) -> list[Session]:
        rows = self._query(
            "SELECT * FROM sessions WHERE user_id = %s ORDER BY created_at DESC",
            (user_id,),
        )
        return [self._row_to_session(r) for r in rows]

    def delete(self, session_id: str) -> None:
        with self._pool.connection() as conn:
            try:
                conn.execute("DELETE FROM messages WHERE session_id = %s", (session_id,))
                conn.execute("DELETE FROM sessions WHERE id = %s", (session_id,))
            except PsycopgError as exc:
                raise ProviderError(f"PG 操作失败：{exc}") from exc

    def append_message(self, session_id: str, message: ChatMessage) -> None:
        with self._pool.connection() as conn:
            try:
                rows = conn.execute(
                    "SELECT 1 FROM sessions WHERE id = %s", (session_id,)
                ).fetchall()
                if not rows:
                    raise NotFoundError(f"会话不存在：{session_id}")
                conn.execute(
                    """INSERT INTO messages
                       (id, session_id, role, content, citations, refused,
                        latency_ms, created_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        uuid.uuid4().hex,
                        session_id,
                        message.role,
                        message.content,
                        _dumps(
                            [
                                {
                                    "doc_id": c.doc_id,
                                    "title": c.title,
                                    "page": c.page,
                                    "section": c.section,
                                    "snippet": c.snippet,
                                    "chunk_id": c.chunk_id,
                                }
                                for c in message.citations
                            ]
                        ),
                        bool(message.refused),
                        message.latency_ms,
                        _now_iso(),
                    ),
                )
            except PsycopgError as exc:
                raise ProviderError(f"PG 操作失败：{exc}") from exc

    def history(self, session_id: str) -> list[ChatMessage]:
        rows = self._query(
            "SELECT * FROM messages WHERE session_id = %s ORDER BY seq", (session_id,)
        )
        result: list[ChatMessage] = []
        for row in rows:
            citations = [
                Citation(
                    doc_id=c.get("doc_id", ""),
                    title=c.get("title", ""),
                    page=c.get("page"),
                    section=c.get("section"),
                    snippet=c.get("snippet", ""),
                    chunk_id=c.get("chunk_id", ""),
                )
                for c in json.loads(row["citations"] or "[]")
            ]
            result.append(
                ChatMessage(
                    role=row["role"],
                    content=row["content"],
                    citations=citations,
                    refused=bool(row["refused"]),
                    latency_ms=row["latency_ms"],
                )
            )
        return result

    # ---- 用户与授权（F-10）----

    def save_user(self, user: User) -> None:
        self._execute(
            """INSERT INTO users (id, username, dept, role, disabled)
               VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT(id) DO UPDATE SET username=excluded.username,
                 dept=excluded.dept, role=excluded.role, disabled=excluded.disabled""",
            (user.id, user.username, user.dept, user.role, bool(user.disabled)),
        )

    @staticmethod
    def _row_to_user(row: dict[str, Any]) -> User:
        return User(
            id=row["id"],
            username=row["username"],
            dept=row["dept"],
            role=row["role"],
            disabled=bool(row["disabled"]),
        )

    def get_user_by_username(self, username: str) -> User | None:
        rows = self._query("SELECT * FROM users WHERE username = %s", (username,))
        return self._row_to_user(rows[0]) if rows else None

    def get_user_by_id(self, user_id: str) -> User | None:
        rows = self._query("SELECT * FROM users WHERE id = %s", (user_id,))
        return self._row_to_user(rows[0]) if rows else None

    def list_users(self) -> list[User]:
        return [self._row_to_user(r) for r in self._query("SELECT * FROM users")]

    # ---- 账号安全字段（等保三级）----

    def get_user_security(self, user_id: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT password_hash, password_changed_at, must_change_password, "
            "failed_attempts, locked_until, last_login_at FROM users WHERE id = %s",
            (user_id,),
        )
        if not rows:
            return None
        row = rows[0]
        return {
            "password_hash": row["password_hash"],
            "password_changed_at": row["password_changed_at"],
            "must_change_password": bool(row["must_change_password"]),
            "failed_attempts": int(row["failed_attempts"]),
            "locked_until": row["locked_until"],
            "last_login_at": row["last_login_at"],
        }

    def set_password(
        self,
        user_id: str,
        password_hash: str,
        *,
        must_change_password: bool = False,
        changed_at: str | None = None,
    ) -> None:
        rowcount = self._execute(
            "UPDATE users SET password_hash = %s, password_changed_at = %s, "
            "must_change_password = %s, failed_attempts = 0, locked_until = NULL "
            "WHERE id = %s",
            (password_hash, changed_at or _now_iso(), bool(must_change_password), user_id),
        )
        if rowcount == 0:
            raise NotFoundError(f"用户不存在：{user_id}")

    _UNSET = object()

    def update_user_security(
        self,
        user_id: str,
        *,
        password_changed_at: object = _UNSET,
        must_change_password: object = _UNSET,
        failed_attempts: object = _UNSET,
        locked_until: object = _UNSET,
        last_login_at: object = _UNSET,
    ) -> None:
        assignments: list[str] = []
        params: list[object] = []
        for column, value in (
            ("password_changed_at", password_changed_at),
            ("must_change_password", must_change_password),
            ("failed_attempts", failed_attempts),
            ("locked_until", locked_until),
            ("last_login_at", last_login_at),
        ):
            if value is self._UNSET:
                continue
            if column == "must_change_password":
                value = bool(value)
            assignments.append(f"{column} = %s")
            params.append(value)
        if not assignments:
            return
        params.append(user_id)
        rowcount = self._execute(
            f"UPDATE users SET {', '.join(assignments)} WHERE id = %s", params
        )
        if rowcount == 0:
            raise NotFoundError(f"用户不存在：{user_id}")

    def record_login_failure(
        self, user_id: str, *, max_failures: int, lock_minutes: int
    ) -> dict[str, Any]:
        """累计失败次数；达到阈值即锁定。行锁保证并发登录下计数原子。"""
        with self._pool.connection() as conn:
            try:
                rows = conn.execute(
                    "SELECT failed_attempts FROM users WHERE id = %s FOR UPDATE",
                    (user_id,),
                ).fetchall()
                if not rows:
                    raise NotFoundError(f"用户不存在：{user_id}")
                attempts = int(rows[0]["failed_attempts"]) + 1
                locked_until: str | None = None
                if attempts >= max(1, max_failures):
                    locked_until = (
                        datetime.now(timezone.utc) + timedelta(minutes=max(lock_minutes, 0))
                    ).isoformat()
                conn.execute(
                    "UPDATE users SET failed_attempts = %s, locked_until = %s "
                    "WHERE id = %s",
                    (attempts, locked_until, user_id),
                )
                return {"failed_attempts": attempts, "locked_until": locked_until}
            except PsycopgError as exc:
                raise ProviderError(f"PG 操作失败：{exc}") from exc

    def reset_login_failure(
        self, user_id: str, *, last_login_at: str | None = None
    ) -> None:
        self._execute(
            "UPDATE users SET failed_attempts = 0, locked_until = NULL, "
            "last_login_at = COALESCE(%s, last_login_at) WHERE id = %s",
            (last_login_at, user_id),
        )

    # ---- TOTP 双因素（T3）----
    # 列由 Alembic t3t0001 添加（users.totp_secret/totp_enabled/
    # totp_confirmed_at/totp_last_step）。读取仅在 FINRAG_TOTP_ENABLE=true
    # 的登录门与 /auth/totp/* 端点发生：开关关闭（默认）时不查询这些列，
    # 未执行迁移的库行为与现状一致。
    #
    # 安全说明（3a）：totp_secret 为哑存储——应用层（auth_service）经
    # SecretBox AES-256-GCM 加密封装，落库值带 enc:v1: 前缀（旧明文行由
    # 迁移 t3t0002 加密；缺钥 dev 兼容明文）。本层不做任何加解密。

    def get_user_totp(self, user_id: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT totp_secret, totp_enabled, totp_confirmed_at, totp_last_step "
            "FROM users WHERE id = %s",
            (user_id,),
        )
        if not rows:
            return None
        row = rows[0]
        return {
            "totp_secret": row["totp_secret"],
            "totp_enabled": bool(row["totp_enabled"]),
            "totp_confirmed_at": row["totp_confirmed_at"],
            "totp_last_step": (
                int(row["totp_last_step"])
                if row["totp_last_step"] is not None
                else None
            ),
        }

    def set_user_totp_secret(self, user_id: str, secret: str) -> None:
        """enroll/重新 enroll：写入新密钥并复位启用状态与重放锚点。"""
        rowcount = self._execute(
            "UPDATE users SET totp_secret = %s, totp_enabled = FALSE, "
            "totp_confirmed_at = NULL, totp_last_step = NULL WHERE id = %s",
            (secret, user_id),
        )
        if rowcount == 0:
            raise NotFoundError(f"用户不存在：{user_id}")

    def confirm_user_totp(
        self, user_id: str, *, confirmed_at: str, last_step: int
    ) -> bool:
        """验证成功即启用；同一步只能确认一次（条件更新防并发重放）。"""
        rowcount = self._execute(
            "UPDATE users SET totp_enabled = TRUE, totp_confirmed_at = %s, "
            "totp_last_step = %s WHERE id = %s "
            "AND (totp_last_step IS NULL OR totp_last_step < %s)",
            (confirmed_at, last_step, user_id, last_step),
        )
        return rowcount > 0

    def disable_user_totp(self, user_id: str) -> None:
        """禁用并清空密钥（含 confirmed_at 与重放锚点）。"""
        rowcount = self._execute(
            "UPDATE users SET totp_secret = NULL, totp_enabled = FALSE, "
            "totp_confirmed_at = NULL, totp_last_step = NULL WHERE id = %s",
            (user_id,),
        )
        if rowcount == 0:
            raise NotFoundError(f"用户不存在：{user_id}")

    def advance_totp_last_step(self, user_id: str, step: int) -> bool:
        """重放锚点单调推进：仅当 step 严格大于现存锚点才更新。"""
        rowcount = self._execute(
            "UPDATE users SET totp_last_step = %s WHERE id = %s "
            "AND (totp_last_step IS NULL OR totp_last_step < %s)",
            (step, user_id, step),
        )
        return rowcount > 0

    def add_password_history(
        self,
        user_id: str,
        password_hash: str,
        *,
        changed_at: str | None = None,
        keep: int = 5,
    ) -> None:
        with self._pool.connection() as conn:
            try:
                conn.execute(
                    "INSERT INTO password_history (user_id, password_hash, changed_at) "
                    "VALUES (%s,%s,%s)",
                    (user_id, password_hash, changed_at or _now_iso()),
                )
                conn.execute(
                    "DELETE FROM password_history WHERE user_id = %s AND id NOT IN "
                    "(SELECT id FROM password_history WHERE user_id = %s "
                    "ORDER BY id DESC LIMIT %s)",
                    (user_id, user_id, max(keep, 0)),
                )
            except PsycopgError as exc:
                raise ProviderError(f"PG 操作失败：{exc}") from exc

    def list_password_history(self, user_id: str, *, limit: int = 5) -> list[str]:
        rows = self._query(
            "SELECT password_hash FROM password_history WHERE user_id = %s "
            "ORDER BY id DESC LIMIT %s",
            (user_id, max(limit, 1)),
        )
        return [row["password_hash"] for row in rows]

    # ---- 登录会话（等保三级）----

    def save_auth_session(self, session: AuthSession) -> None:
        self._execute(
            """INSERT INTO auth_sessions
               (token_hash, user_id, created_at, expires_at, last_seen_at, scope)
               VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT(token_hash) DO UPDATE SET
                 user_id=excluded.user_id, created_at=excluded.created_at,
                 expires_at=excluded.expires_at,
                 last_seen_at=excluded.last_seen_at, scope=excluded.scope""",
            (
                session.token_hash,
                session.user_id,
                session.created_at,
                session.expires_at,
                session.last_seen_at,
                session.scope,
            ),
        )

    @staticmethod
    def _row_to_auth_session(row: dict[str, Any]) -> AuthSession:
        return AuthSession(
            token_hash=row["token_hash"],
            user_id=row["user_id"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            last_seen_at=row["last_seen_at"],
            scope=row["scope"],
        )

    def get_auth_session(self, token_hash: str) -> AuthSession | None:
        rows = self._query(
            "SELECT * FROM auth_sessions WHERE token_hash = %s", (token_hash,)
        )
        return self._row_to_auth_session(rows[0]) if rows else None

    def touch_auth_session(
        self, token_hash: str, *, last_seen_at: str | None = None
    ) -> None:
        self._execute(
            "UPDATE auth_sessions SET last_seen_at = %s WHERE token_hash = %s",
            (last_seen_at or _now_iso(), token_hash),
        )

    def delete_auth_session(self, token_hash: str) -> None:
        self._execute("DELETE FROM auth_sessions WHERE token_hash = %s", (token_hash,))

    def prune_user_auth_sessions(self, user_id: str, *, keep: int = 3) -> int:
        return self._execute(
            "DELETE FROM auth_sessions WHERE user_id = %s AND token_hash NOT IN "
            "(SELECT token_hash FROM auth_sessions WHERE user_id = %s "
            "ORDER BY seq DESC LIMIT %s)",
            (user_id, user_id, max(keep, 0)),
        )

    def prune_user_auth_sessions_except(
        self, user_id: str, token_hash: str
    ) -> int:
        """吊销该用户除指定会话外的全部会话（MFA 绑定保留当前会话）。"""
        return self._execute(
            "DELETE FROM auth_sessions WHERE user_id = %s AND token_hash != %s",
            (user_id, token_hash),
        )

    def prune_auth_sessions(
        self, *, idle_minutes: int = 30, now: str | None = None
    ) -> int:
        moment = datetime.fromisoformat(now) if now else datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        idle_cutoff = (moment - timedelta(minutes=max(idle_minutes, 0))).isoformat()
        return self._execute(
            "DELETE FROM auth_sessions WHERE expires_at <= %s OR last_seen_at <= %s",
            (moment.isoformat(), idle_cutoff),
        )

    def add_grant(self, grant: PermissionGrant) -> None:
        self._execute(
            "INSERT INTO grants (subject, subject_type, corpus_id, data_level) "
            "VALUES (%s,%s,%s,%s)",
            (
                grant.subject,
                grant.subject_type,
                grant.corpus_id,
                grant.data_level.value,
            ),
        )

    def save_grant(self, grant: PermissionGrant) -> bool:
        """幂等保存授权条目：同一事务内先查后插（对等 SqliteStore 锁内语义）。"""
        with self._pool.connection() as conn:
            try:
                exists = conn.execute(
                    "SELECT 1 FROM grants WHERE subject=%s AND subject_type=%s "
                    "AND corpus_id=%s AND data_level=%s LIMIT 1",
                    (
                        grant.subject,
                        grant.subject_type,
                        grant.corpus_id,
                        grant.data_level.value,
                    ),
                ).fetchone()
                if exists:
                    return False
                conn.execute(
                    "INSERT INTO grants (subject, subject_type, corpus_id, data_level) "
                    "VALUES (%s,%s,%s,%s)",
                    (
                        grant.subject,
                        grant.subject_type,
                        grant.corpus_id,
                        grant.data_level.value,
                    ),
                )
                return True
            except PsycopgError as exc:
                raise ProviderError(f"PG 操作失败：{exc}") from exc

    def list_grants(self) -> list[PermissionGrant]:
        return [
            PermissionGrant(
                subject=r["subject"],
                subject_type=r["subject_type"],
                corpus_id=r["corpus_id"],
                data_level=DataLevel(r["data_level"]),
            )
            for r in self._query("SELECT * FROM grants")
        ]

    # ---- 审计（F-11）----

    def log(self, event: AuditEvent) -> None:
        """写入审计事件并延伸 SHA-256 哈希链（按显式 seq 单调序）。

        ``pg_advisory_xact_lock`` 串行「读链尾 + 插入 + 更新链头」，确保多
        连接/多进程下不分叉；锁随事务提交自动释放。
        """
        with self._pool.connection() as conn:
            try:
                conn.execute(
                    "SELECT pg_advisory_xact_lock(%s)", (_AUDIT_CHAIN_LOCK_KEY,)
                )
                row = conn.execute(
                    "SELECT hash FROM audit_events ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                prev_hash = row["hash"] if row else ""
                digest = audit_hash(
                    event_id=event.id,
                    ts=event.ts,
                    user_id=event.user_id,
                    action=event.action,
                    resource=event.resource,
                    detail=event.detail,
                    outcome=event.outcome,
                    prev_hash=prev_hash,
                )
                cur = conn.execute(
                    """INSERT INTO audit_events
                       (id, ts, user_id, action, resource, detail, outcome,
                        prev_hash, hash)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING seq""",
                    (
                        event.id,
                        event.ts,
                        event.user_id,
                        event.action,
                        event.resource,
                        _dumps(event.detail),
                        event.outcome,
                        prev_hash,
                        digest,
                    ),
                )
                seq = cur.fetchone()["seq"]
                conn.execute(
                    "INSERT INTO audit_chain_head (id, last_seq, last_hash) "
                    "VALUES (1, %s, %s) ON CONFLICT(id) DO UPDATE SET "
                    "last_seq = excluded.last_seq, last_hash = excluded.last_hash",
                    (seq, digest),
                )
            except PsycopgError as exc:
                raise ProviderError(f"审计写入失败：{exc}") from exc

    def verify_audit_chain(self) -> bool:
        """按 seq 重算哈希链，返回是否完整（篡改/断裂为 False）。"""
        return self.audit_chain_status()[0]

    def audit_chain_status(self) -> tuple[bool, str]:
        """校验审计哈希链并返回 (是否完整, 说明)——语义对等 SqliteStore。"""
        rows = self._query(
            "SELECT seq, id, ts, user_id, action, resource, detail, outcome, "
            "prev_hash, hash FROM audit_events ORDER BY seq"
        )
        prev_hash = ""
        for index, row in enumerate(rows):
            if index > 0 and row["prev_hash"] != prev_hash:
                return False, f"审计链断裂：事件 {row['id']} 的 prev_hash 不匹配"
            expected = audit_hash(
                event_id=row["id"],
                ts=row["ts"],
                user_id=row["user_id"],
                action=row["action"],
                resource=row["resource"],
                detail=parse_audit_detail(row["detail"]),
                outcome=row["outcome"],
                prev_hash=row["prev_hash"],
            )
            if row["hash"] != expected:
                return False, f"审计链被篡改：事件 {row['id']} 的哈希不匹配"
            prev_hash = row["hash"]

        head_rows = self._query(
            "SELECT last_seq, last_hash FROM audit_chain_head WHERE id = 1"
        )
        if not head_rows:
            return False, "缺少审计链头锚点，无法确认完整性"
        head = head_rows[0]
        if not rows:
            if head["last_seq"]:
                return False, "审计事件为空但链头非空，疑似被清空"
            return True, "审计链完整（0 条）"
        last = rows[-1]
        if last["seq"] != head["last_seq"] or last["hash"] != head["last_hash"]:
            return False, "审计链尾部与链头锚点不一致（疑似截断或未入链追加）"
        return True, f"审计链完整（{len(rows)} 条）"

    def query(
        self,
        *,
        user_id: str | None = None,
        action: str | None = None,
        since: str | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        clauses: list[str] = []
        params: list[object] = []
        if user_id:
            clauses.append("user_id = %s")
            params.append(user_id)
        if action:
            clauses.append("action = %s")
            params.append(action)
        if since:
            clauses.append("ts >= %s")
            params.append(since)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(limit, 1))
        rows = self._query(
            f"SELECT * FROM audit_events {where} ORDER BY ts DESC LIMIT %s", params
        )
        return [
            AuditEvent(
                id=r["id"],
                ts=r["ts"],
                user_id=r["user_id"],
                action=r["action"],
                resource=r["resource"],
                detail=json.loads(r["detail"] or "{}"),
                outcome=r["outcome"],
            )
            for r in rows
        ]

    def prune_audit(self, retention_days: int) -> int:
        if retention_days <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
        return self._execute("DELETE FROM audit_events WHERE ts < %s", (cutoff,))
