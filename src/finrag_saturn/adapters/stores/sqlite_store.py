"""SQLite 存储适配器（F-03/07/09/11）：元数据、切片、向量、会话、审计、索引状态。

WAL 模式 + 单连接互斥锁；NF-02 并发或写入争用超限时，按同 Protocol 切换 PostgreSQL。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from array import array
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from finrag_saturn.core.exceptions import NotFoundError, ProviderError
from finrag_saturn.core.security.audit_chain import (
    audit_hash as _audit_hash,
)
from finrag_saturn.core.security.audit_chain import (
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

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    corpus_id TEXT NOT NULL,
    title TEXT NOT NULL,
    source_uri TEXT NOT NULL,
    format TEXT NOT NULL,
    data_level TEXT NOT NULL,
    parse_status TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    meta TEXT NOT NULL DEFAULT '{}',
    effective_date TEXT,
    expiry_date TEXT,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_corpus ON documents(corpus_id);
CREATE INDEX IF NOT EXISTS idx_documents_source ON documents(corpus_id, source_uri);

CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    storage_backend TEXT NOT NULL,
    storage_key TEXT NOT NULL,
    original_name TEXT NOT NULL,
    content_type TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (sha256, storage_backend)
);
CREATE INDEX IF NOT EXISTS idx_files_sha ON files(sha256);

CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    corpus_id TEXT NOT NULL,
    data_level TEXT NOT NULL,
    seq INTEGER NOT NULL,
    text TEXT NOT NULL,
    page INTEGER,
    section TEXT,
    anchor TEXT NOT NULL DEFAULT '{}',
    is_table INTEGER NOT NULL DEFAULT 0,
    vector_ref TEXT
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
CREATE INDEX IF NOT EXISTS idx_chunks_corpus ON chunks(corpus_id);

CREATE TABLE IF NOT EXISTS vectors (
    chunk_id TEXT PRIMARY KEY,
    dim INTEGER NOT NULL,
    vec BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS index_state (
    corpus_id TEXT PRIMARY KEY,
    doc_count INTEGER NOT NULL DEFAULT 0,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    phase TEXT NOT NULL DEFAULT 'idle',
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    citations TEXT NOT NULL DEFAULT '[]',
    refused INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    dept TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    disabled INTEGER NOT NULL DEFAULT 0,
    password_hash TEXT NOT NULL DEFAULT '',
    password_changed_at TEXT,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    last_login_at TEXT,
    totp_secret TEXT,
    totp_enabled INTEGER NOT NULL DEFAULT 0,
    totp_confirmed_at TEXT,
    totp_last_step INTEGER
);

CREATE TABLE IF NOT EXISTS password_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    changed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_password_history_user ON password_history(user_id, id);

CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    scope TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);

CREATE TABLE IF NOT EXISTS grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    corpus_id TEXT NOT NULL,
    data_level TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    user_id TEXT NOT NULL,
    action TEXT NOT NULL,
    resource TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '{}',
    outcome TEXT NOT NULL DEFAULT 'ok',
    prev_hash TEXT NOT NULL DEFAULT '',
    hash TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_events(ts);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_events(user_id);

CREATE TABLE IF NOT EXISTS audit_chain_head (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_rowid INTEGER NOT NULL DEFAULT 0,
    last_hash TEXT NOT NULL DEFAULT ''
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


class SqliteStore:
    """SessionStore / AuditLogger / 文档元数据与索引持久化的 SQLite 实现。"""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._drop_empty_legacy_schema()
            self._conn.executescript(_SCHEMA)
            self._migrate_schema()
            self._conn.commit()

    def _drop_empty_legacy_schema(self) -> None:
        """M0 骨架库（documents.source_path）与一期模型不兼容：表为空时直接重建。"""
        tables = {
            row[0]
            for row in self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "documents" not in tables:
            return
        legacy_tables = {"embeddings", "chunks", "documents", "index_meta"}
        legacy_columns = {
            "id", "source_path", "title", "file_type", "content_hash",
            "size_bytes", "created_at", "updated_at", "metadata",
        }
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(documents)")}
        if "corpus_id" in columns or not columns <= legacy_columns:
            return
        for name in {"documents", "chunks", "embeddings"} & tables:
            count = self._conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            if count:
                raise ProviderError(
                    "检测到 M0 骨架版数据库且含数据，与一期 schema 不兼容；"
                    f"请先备份并移走 {self.db_path} 后重启。"
                )
        for name in legacy_tables & tables:
            self._conn.execute(f"DROP TABLE {name}")
        self._conn.commit()

    def _migrate_schema(self) -> None:
        """幂等增量迁移：认证列、会话/口令历史表、角色迁移与审计哈希链回填。"""
        user_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(users)")
        }
        for name, decl in (
            ("password_hash", "TEXT NOT NULL DEFAULT ''"),
            ("password_changed_at", "TEXT"),
            ("must_change_password", "INTEGER NOT NULL DEFAULT 0"),
            ("failed_attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("locked_until", "TEXT"),
            ("last_login_at", "TEXT"),
            # T3 TOTP：老库无 migration 体系，启动时幂等补列（值语义同建表默认）。
            ("totp_secret", "TEXT"),
            ("totp_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("totp_confirmed_at", "TEXT"),
            ("totp_last_step", "INTEGER"),
        ):
            if name not in user_columns:
                self._conn.execute(f"ALTER TABLE users ADD COLUMN {name} {decl}")

        audit_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(audit_events)")
        }
        for name, decl in (
            ("prev_hash", "TEXT NOT NULL DEFAULT ''"),
            ("hash", "TEXT NOT NULL DEFAULT ''"),
        ):
            if name not in audit_columns:
                self._conn.execute(f"ALTER TABLE audit_events ADD COLUMN {name} {decl}")

        # 文件存储字段：仅 ALTER ADD COLUMN，不删/重建 documents 表（旧库兼容）。
        document_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(documents)")
        }
        for name, decl in (("file_id", "TEXT"), ("sha256", "TEXT")):
            if name not in document_columns:
                self._conn.execute(f"ALTER TABLE documents ADD COLUMN {name} {decl}")
        # 列存在后建索引；不能放进 _SCHEMA，否则老库建表前执行会失败。
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_file ON documents(file_id)"
        )

        # 一期 admin 角色迁移为 sysadmin（幂等）。
        self._conn.execute("UPDATE users SET role = 'sysadmin' WHERE role = 'admin'")
        self._backfill_audit_chain()

    def _backfill_audit_chain(self) -> None:
        """仅回填尚未计算哈希的历史记录，保持既有链不变（防启动自动“修复”篡改）。

        同时维护 ``audit_chain_head`` 链头锚点：仅在锚点缺失时按当前末条记录
        建立；已存在的锚点绝不在启动时覆盖，否则尾部删除将无法被发现。
        """
        rows = self._conn.execute(
            "SELECT rowid, id, ts, user_id, action, resource, detail, outcome, hash "
            "FROM audit_events ORDER BY rowid"
        ).fetchall()
        prev = ""
        updates: list[tuple[str, str, int]] = []
        for row in rows:
            if row["hash"]:
                prev = row["hash"]
                continue
            digest = _audit_hash(
                event_id=row["id"],
                ts=row["ts"],
                user_id=row["user_id"],
                action=row["action"],
                resource=row["resource"],
                detail=parse_audit_detail(row["detail"]),
                outcome=row["outcome"],
                prev_hash=prev,
            )
            updates.append((prev, digest, row["rowid"]))
            prev = digest
        if updates:
            self._conn.executemany(
                "UPDATE audit_events SET prev_hash = ?, hash = ? WHERE rowid = ?",
                updates,
            )
        head_exists = self._conn.execute(
            "SELECT 1 FROM audit_chain_head WHERE id = 1"
        ).fetchone()
        if head_exists is None:
            last_rowid = rows[-1]["rowid"] if rows else 0
            last_hash = prev if rows else ""
            self._conn.execute(
                "INSERT INTO audit_chain_head (id, last_rowid, last_hash) "
                "VALUES (1, ?, ?)",
                (last_rowid, last_hash),
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _execute(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Cursor:
        with self._lock:
            try:
                cur = self._conn.execute(sql, params)
                self._conn.commit()
                return cur
            except sqlite3.Error as exc:  # pragma: no cover - 防御性包装
                raise ProviderError(f"SQLite 操作失败：{exc}") from exc

    def _query(self, sql: str, params: Sequence[object] = ()) -> list[sqlite3.Row]:
        with self._lock:
            try:
                return self._conn.execute(sql, params).fetchall()
            except sqlite3.Error as exc:  # pragma: no cover
                raise ProviderError(f"SQLite 查询失败：{exc}") from exc

    # ---- 文档元数据（F-09）----

    def save_document(self, doc: Document) -> None:
        doc.created_at = doc.created_at or _now_iso()
        self._execute(
            """INSERT INTO documents
               (id, corpus_id, title, source_uri, format, data_level, parse_status,
                version, meta, effective_date, expiry_date, created_by, created_at,
                file_id, sha256)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
        cur = self._execute(
            "UPDATE documents SET effective_date=?, expiry_date=? WHERE id=?",
            (effective_date, expiry_date, document_id),
        )
        return bool(cur.rowcount and cur.rowcount > 0)

    def update_document_if_exists(self, doc: Document) -> bool:
        """仅更新已存在文档行；不存在返回 False，绝不插入（防止已删文档复活）。

        解析/提交/失败/中断恢复等「行已存在后」的写回一律走本方法。与
        ``save_document``（UPSERT，仅供首次登记等有意插入场景）不同，本方法
        在同一 SQL 语句内完成「存在性判断 + 更新」，避免删除与写回竞态下把
        已删除的行重新插入。不更新 ``created_at``。
        """
        cur = self._execute(
            """UPDATE documents SET
                 corpus_id=?, title=?, source_uri=?, format=?, data_level=?,
                 parse_status=?, version=?, meta=?, effective_date=?, expiry_date=?,
                 created_by=?, file_id=?, sha256=?
               WHERE id=?""",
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
        return bool(cur.rowcount and cur.rowcount > 0)

    @staticmethod
    def _row_to_document(row: sqlite3.Row) -> Document:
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
        rows = self._query("SELECT * FROM documents WHERE id = ?", (document_id,))
        return self._row_to_document(rows[0]) if rows else None

    def find_document_by_source(self, corpus_id: str, source_uri: str) -> Document | None:
        rows = self._query(
            "SELECT * FROM documents WHERE corpus_id = ? AND source_uri = ? "
            "ORDER BY version DESC LIMIT 1",
            (corpus_id, source_uri),
        )
        return self._row_to_document(rows[0]) if rows else None

    def list_documents(self, *, corpus_id: str | None = None) -> list[Document]:
        if corpus_id:
            rows = self._query(
                "SELECT * FROM documents WHERE corpus_id = ? ORDER BY created_at DESC",
                (corpus_id,),
            )
        else:
            rows = self._query("SELECT * FROM documents ORDER BY created_at DESC")
        return [self._row_to_document(r) for r in rows]

    def delete_document(self, document_id: str) -> None:
        if self.get_document(document_id) is None:
            raise NotFoundError(f"文档不存在：{document_id}")
        self._execute("DELETE FROM documents WHERE id = ?", (document_id,))

    def delete_document_if_terminal(self, document_id: str) -> bool:
        """仅当文档处于 indexed/failed 时删除行；返回是否删除。

        用于删除与重提的原子裁决：单条条件 DELETE 在同一语句内完成「状态判断 +
        删除」。重提已把行置为 pending/parsing/indexing 时返回 False（删除方
        让位给重提）；不存在或非终态返回 False，不抛异常。删除返回 True 后，
        重提的后续条件写都会因行不存在而失败，不会再有新切片落库。
        """
        cur = self._execute(
            "DELETE FROM documents WHERE id = ? "
            "AND parse_status IN ('indexed','failed')",
            (document_id,),
        )
        return bool(cur.rowcount and cur.rowcount > 0)

    def update_parse_status(
        self,
        document_id: str,
        status: str | ParseStatus,
        *,
        error: str | None = None,
        error_type: str | None = None,
    ) -> None:
        rows = self._query("SELECT meta FROM documents WHERE id = ?", (document_id,))
        if not rows:
            raise NotFoundError(f"文档不存在：{document_id}")
        meta = json.loads(rows[0]["meta"] or "{}")
        if error is not None:
            meta["error"] = error
        if error_type is not None:
            meta["error_type"] = error_type
        value = status.value if isinstance(status, ParseStatus) else status
        self._execute(
            "UPDATE documents SET parse_status = ?, meta = ? WHERE id = ?",
            (value, _dumps(meta), document_id),
        )

    # ---- 文件存储记录 ----

    def save_file(self, record: StoredFile) -> bool:
        """按 (sha256, backend) 去重插入；返回是否真正新建了记录。"""
        record.created_at = record.created_at or _now_iso()
        cur = self._execute(
            """INSERT OR IGNORE INTO files
               (id, sha256, storage_backend, storage_key, original_name,
                content_type, size_bytes, created_by, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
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
        return bool(cur.rowcount and cur.rowcount > 0)

    @staticmethod
    def _row_to_file(row: sqlite3.Row) -> StoredFile:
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
        rows = self._query("SELECT * FROM files WHERE id = ?", (file_id,))
        return self._row_to_file(rows[0]) if rows else None

    def get_file_by_sha(self, sha256: str, backend: str) -> StoredFile | None:
        rows = self._query(
            "SELECT * FROM files WHERE sha256 = ? AND storage_backend = ?",
            (sha256, backend),
        )
        return self._row_to_file(rows[0]) if rows else None

    def delete_file(self, file_id: str) -> None:
        self._execute("DELETE FROM files WHERE id = ?", (file_id,))

    def count_documents_by_file(self, file_id: str) -> int:
        rows = self._query(
            "SELECT COUNT(*) AS n FROM documents WHERE file_id = ?", (file_id,)
        )
        return int(rows[0]["n"])

    # ---- 切片与向量（F-03）----

    def save_chunks(
        self,
        chunks: Sequence[Chunk],
        *,
        corpus_id: str,
        data_level: str,
    ) -> None:
        if not chunks:
            return
        with self._lock:
            try:
                self._conn.executemany(
                    """INSERT OR REPLACE INTO chunks
                       (id, doc_id, corpus_id, data_level, seq, text, page, section,
                        anchor, is_table, vector_ref)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    [
                        (
                            c.id,
                            c.doc_id,
                            corpus_id,
                            data_level,
                            c.seq,
                            c.text,
                            c.page,
                            c.section,
                            _dumps(c.anchor),
                            1 if c.is_table else 0,
                            c.vector_ref,
                        )
                        for c in chunks
                    ],
                )
                self._conn.commit()
            except sqlite3.Error as exc:  # pragma: no cover
                raise ProviderError(f"切片写入失败：{exc}") from exc

    def get_chunk(self, chunk_id: str) -> tuple[Chunk, str, str] | None:
        """按 id 取单个切片（原文预览）；不存在返回 None。"""
        rows = self._query("SELECT * FROM chunks WHERE id = ?", (chunk_id,))
        if not rows:
            return None
        row = rows[0]
        return (
            Chunk(
                id=row["id"],
                doc_id=row["doc_id"],
                seq=row["seq"],
                text=row["text"],
                page=row["page"],
                section=row["section"],
                anchor=json.loads(row["anchor"] or "{}"),
                vector_ref=row["vector_ref"],
                is_table=bool(row["is_table"]),
            ),
            row["corpus_id"],
            row["data_level"],
        )

    def list_chunks(
        self, document_id: str, *, limit: int = 20, offset: int = 0
    ) -> list[Chunk]:
        """管理端切片审计：按文档分页读取切片（不含向量）。"""
        rows = self._query(
            "SELECT * FROM chunks WHERE doc_id = ? ORDER BY seq LIMIT ? OFFSET ?",
            (document_id, max(1, min(limit, 200)), max(0, offset)),
        )
        return [
            Chunk(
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
            for row in rows
        ]

    def load_chunks(self) -> list[tuple[Chunk, str, str]]:
        rows = self._query("SELECT * FROM chunks ORDER BY doc_id, seq")
        result: list[tuple[Chunk, str, str]] = []
        for row in rows:
            chunk = Chunk(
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
            result.append((chunk, row["corpus_id"], row["data_level"]))
        return result

    def delete_chunks(self, document_id: str) -> list[str]:
        rows = self._query("SELECT id FROM chunks WHERE doc_id = ?", (document_id,))
        chunk_ids = [r["id"] for r in rows]
        if chunk_ids:
            placeholders = ",".join("?" for _ in chunk_ids)
            with self._lock:
                self._conn.execute(
                    f"DELETE FROM vectors WHERE chunk_id IN ({placeholders})", chunk_ids
                )
                self._conn.execute("DELETE FROM chunks WHERE doc_id = ?", (document_id,))
                self._conn.commit()
        return chunk_ids

    def save_vectors(self, vectors: dict[str, Sequence[float]]) -> None:
        if not vectors:
            return
        with self._lock:
            try:
                self._conn.executemany(
                    "INSERT OR REPLACE INTO vectors (chunk_id, dim, vec) VALUES (?,?,?)",
                    [
                        (chunk_id, len(vec), array("f", vec).tobytes())
                        for chunk_id, vec in vectors.items()
                    ],
                )
                self._conn.commit()
            except sqlite3.Error as exc:  # pragma: no cover
                raise ProviderError(f"向量写入失败：{exc}") from exc

    def load_vectors(self) -> dict[str, list[float]]:
        rows = self._query("SELECT chunk_id, dim, vec FROM vectors")
        result: dict[str, list[float]] = {}
        for row in rows:
            buf = array("f")
            buf.frombytes(row["vec"])
            result[row["chunk_id"]] = list(buf)[: row["dim"]]
        return result

    # ---- 索引状态（F-03）----

    def save_index_stats(self, stats: IndexStats) -> None:
        self._execute(
            """INSERT INTO index_state (corpus_id, doc_count, chunk_count, phase, updated_at)
               VALUES (?,?,?,?,?)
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
    def _row_to_stats(row: sqlite3.Row) -> IndexStats:
        return IndexStats(
            corpus_id=row["corpus_id"],
            doc_count=row["doc_count"],
            chunk_count=row["chunk_count"],
            phase=row["phase"],
            updated_at=row["updated_at"],
        )

    def index_stats(self, corpus_id: str) -> IndexStats | None:
        rows = self._query("SELECT * FROM index_state WHERE corpus_id = ?", (corpus_id,))
        return self._row_to_stats(rows[0]) if rows else None

    def list_index_stats(self) -> list[IndexStats]:
        return [self._row_to_stats(r) for r in self._query("SELECT * FROM index_state")]

    def count_documents(self, corpus_id: str | None = None) -> int:
        if corpus_id:
            rows = self._query(
                "SELECT COUNT(*) AS n FROM documents WHERE corpus_id = ?", (corpus_id,)
            )
        else:
            rows = self._query("SELECT COUNT(*) AS n FROM documents")
        return int(rows[0]["n"])

    def count_indexed_documents(self, corpus_id: str | None = None) -> int:
        """索引口径文档数：只统计已产生切片（已入索引）的文档。

        登记但解析失败（parse_status=failed、无切片行）的文档不属于索引
        内容，不得出现在 /index/stats 或 rebuild 响应里——否则接入失败后
        重建会让同一语料的 doc_count 在两个管理端点间漂移（e2e IDX-04）。
        """
        if corpus_id:
            rows = self._query(
                "SELECT COUNT(DISTINCT doc_id) AS n FROM chunks WHERE corpus_id = ?",
                (corpus_id,),
            )
        else:
            rows = self._query("SELECT COUNT(DISTINCT doc_id) AS n FROM chunks")
        return int(rows[0]["n"])

    def count_chunks(self, corpus_id: str | None = None) -> int:
        if corpus_id:
            rows = self._query(
                "SELECT COUNT(*) AS n FROM chunks WHERE corpus_id = ?", (corpus_id,)
            )
        else:
            rows = self._query("SELECT COUNT(*) AS n FROM chunks")
        return int(rows[0]["n"])

    # ---- 会话（F-07）----

    def create(self, user_id: str, *, title: str = "") -> str:
        session_id = uuid.uuid4().hex
        self._execute(
            "INSERT INTO sessions (id, user_id, title, created_at) VALUES (?,?,?,?)",
            (session_id, user_id, title, _now_iso()),
        )
        return session_id

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> Session:
        return Session(
            id=row["id"], user_id=row["user_id"], title=row["title"], created_at=row["created_at"]
        )

    def get_session(self, session_id: str) -> Session | None:
        rows = self._query("SELECT * FROM sessions WHERE id = ?", (session_id,))
        return self._row_to_session(rows[0]) if rows else None

    def list_sessions(self, user_id: str) -> list[Session]:
        rows = self._query(
            "SELECT * FROM sessions WHERE user_id = ? ORDER BY created_at DESC", (user_id,)
        )
        return [self._row_to_session(r) for r in rows]

    def delete(self, session_id: str) -> None:
        self._execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        self._execute("DELETE FROM sessions WHERE id = ?", (session_id,))

    def append_message(self, session_id: str, message: ChatMessage) -> None:
        if self.get_session(session_id) is None:
            raise NotFoundError(f"会话不存在：{session_id}")
        self._execute(
            """INSERT INTO messages
               (id, session_id, role, content, citations, refused, latency_ms, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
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
                1 if message.refused else 0,
                message.latency_ms,
                _now_iso(),
            ),
        )

    def history(self, session_id: str) -> list[ChatMessage]:
        rows = self._query(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY rowid", (session_id,)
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
            """INSERT INTO users (id, username, dept, role, disabled) VALUES (?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET username=excluded.username, dept=excluded.dept,
                 role=excluded.role, disabled=excluded.disabled""",
            (user.id, user.username, user.dept, user.role, 1 if user.disabled else 0),
        )

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> User:
        return User(
            id=row["id"],
            username=row["username"],
            dept=row["dept"],
            role=row["role"],
            disabled=bool(row["disabled"]),
        )

    def get_user_by_username(self, username: str) -> User | None:
        rows = self._query("SELECT * FROM users WHERE username = ?", (username,))
        return self._row_to_user(rows[0]) if rows else None

    def get_user_by_id(self, user_id: str) -> User | None:
        rows = self._query("SELECT * FROM users WHERE id = ?", (user_id,))
        return self._row_to_user(rows[0]) if rows else None

    def list_users(self) -> list[User]:
        return [self._row_to_user(r) for r in self._query("SELECT * FROM users")]

    # ---- 账号安全字段（等保三级）----

    def get_user_security(self, user_id: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT password_hash, password_changed_at, must_change_password, "
            "failed_attempts, locked_until, last_login_at FROM users WHERE id = ?",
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
        cur = self._execute(
            "UPDATE users SET password_hash = ?, password_changed_at = ?, "
            "must_change_password = ?, failed_attempts = 0, locked_until = NULL "
            "WHERE id = ?",
            (
                password_hash,
                changed_at or _now_iso(),
                1 if must_change_password else 0,
                user_id,
            ),
        )
        if cur.rowcount == 0:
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
                value = 1 if value else 0
            assignments.append(f"{column} = ?")
            params.append(value)
        if not assignments:
            return
        params.append(user_id)
        cur = self._execute(
            f"UPDATE users SET {', '.join(assignments)} WHERE id = ?", params
        )
        if cur.rowcount == 0:
            raise NotFoundError(f"用户不存在：{user_id}")

    def record_login_failure(
        self, user_id: str, *, max_failures: int, lock_minutes: int
    ) -> dict[str, Any]:
        """累计失败次数；达到阈值即锁定，返回最新状态供服务层审计。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT failed_attempts FROM users WHERE id = ?", (user_id,)
            ).fetchall()
            if not rows:
                raise NotFoundError(f"用户不存在：{user_id}")
            attempts = int(rows[0]["failed_attempts"]) + 1
            locked_until: str | None = None
            if attempts >= max(1, max_failures):
                locked_until = (
                    datetime.now(timezone.utc) + timedelta(minutes=max(lock_minutes, 0))
                ).isoformat()
            self._conn.execute(
                "UPDATE users SET failed_attempts = ?, locked_until = ? WHERE id = ?",
                (attempts, locked_until, user_id),
            )
            self._conn.commit()
        return {"failed_attempts": attempts, "locked_until": locked_until}

    def reset_login_failure(
        self, user_id: str, *, last_login_at: str | None = None
    ) -> None:
        self._execute(
            "UPDATE users SET failed_attempts = 0, locked_until = NULL, "
            "last_login_at = COALESCE(?, last_login_at) WHERE id = ?",
            (last_login_at, user_id),
        )

    # ---- TOTP 双因素（T3）----
    # 安全说明（3a）：totp_secret 为哑存储——应用层（auth_service）经
    # SecretBox AES-256-GCM 加密封装，落库值带 enc:v1: 前缀；本层不做任何
    # 加解密，列值绝不回显到日志/审计/普通查询。

    def get_user_totp(self, user_id: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT totp_secret, totp_enabled, totp_confirmed_at, totp_last_step "
            "FROM users WHERE id = ?",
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
        cur = self._execute(
            "UPDATE users SET totp_secret = ?, totp_enabled = 0, "
            "totp_confirmed_at = NULL, totp_last_step = NULL WHERE id = ?",
            (secret, user_id),
        )
        if cur.rowcount == 0:
            raise NotFoundError(f"用户不存在：{user_id}")

    def confirm_user_totp(
        self, user_id: str, *, confirmed_at: str, last_step: int
    ) -> bool:
        """验证成功即启用；同一步只能确认一次（条件更新防并发重放）。"""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE users SET totp_enabled = 1, totp_confirmed_at = ?, "
                "totp_last_step = ? WHERE id = ? "
                "AND (totp_last_step IS NULL OR totp_last_step < ?)",
                (confirmed_at, last_step, user_id, last_step),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def disable_user_totp(self, user_id: str) -> None:
        """禁用并清空密钥（含 confirmed_at 与重放锚点）。"""
        cur = self._execute(
            "UPDATE users SET totp_secret = NULL, totp_enabled = 0, "
            "totp_confirmed_at = NULL, totp_last_step = NULL WHERE id = ?",
            (user_id,),
        )
        if cur.rowcount == 0:
            raise NotFoundError(f"用户不存在：{user_id}")

    def advance_totp_last_step(self, user_id: str, step: int) -> bool:
        """重放锚点单调推进：仅当 step 严格大于现存锚点才更新。"""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE users SET totp_last_step = ? WHERE id = ? "
                "AND (totp_last_step IS NULL OR totp_last_step < ?)",
                (step, user_id, step),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def add_password_history(
        self,
        user_id: str,
        password_hash: str,
        *,
        changed_at: str | None = None,
        keep: int = 5,
    ) -> None:
        self._execute(
            "INSERT INTO password_history (user_id, password_hash, changed_at) "
            "VALUES (?,?,?)",
            (user_id, password_hash, changed_at or _now_iso()),
        )
        # 历史仅保留最近 keep 条，避免无限增长（复用检查固定回看 5 次）。
        self._execute(
            "DELETE FROM password_history WHERE user_id = ? AND id NOT IN "
            "(SELECT id FROM password_history WHERE user_id = ? "
            "ORDER BY id DESC LIMIT ?)",
            (user_id, user_id, max(keep, 0)),
        )

    def list_password_history(self, user_id: str, *, limit: int = 5) -> list[str]:
        rows = self._query(
            "SELECT password_hash FROM password_history WHERE user_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (user_id, max(limit, 1)),
        )
        return [row["password_hash"] for row in rows]

    # ---- 登录会话（等保三级）----

    def save_auth_session(self, session: AuthSession) -> None:
        self._execute(
            "INSERT OR REPLACE INTO auth_sessions "
            "(token_hash, user_id, created_at, expires_at, last_seen_at, scope) "
            "VALUES (?,?,?,?,?,?)",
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
    def _row_to_auth_session(row: sqlite3.Row) -> AuthSession:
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
            "SELECT * FROM auth_sessions WHERE token_hash = ?", (token_hash,)
        )
        return self._row_to_auth_session(rows[0]) if rows else None

    def touch_auth_session(
        self, token_hash: str, *, last_seen_at: str | None = None
    ) -> None:
        self._execute(
            "UPDATE auth_sessions SET last_seen_at = ? WHERE token_hash = ?",
            (last_seen_at or _now_iso(), token_hash),
        )

    def delete_auth_session(self, token_hash: str) -> None:
        self._execute(
            "DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,)
        )

    def prune_user_auth_sessions(self, user_id: str, *, keep: int = 3) -> int:
        cur = self._execute(
            "DELETE FROM auth_sessions WHERE user_id = ? AND token_hash NOT IN "
            "(SELECT token_hash FROM auth_sessions WHERE user_id = ? "
            "ORDER BY rowid DESC LIMIT ?)",
            (user_id, user_id, max(keep, 0)),
        )
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

    def prune_user_auth_sessions_except(
        self, user_id: str, token_hash: str
    ) -> int:
        """吊销该用户除指定会话外的全部会话（MFA 绑定保留当前会话）。"""
        cur = self._execute(
            "DELETE FROM auth_sessions WHERE user_id = ? AND token_hash != ?",
            (user_id, token_hash),
        )
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

    def prune_auth_sessions(
        self, *, idle_minutes: int = 30, now: str | None = None
    ) -> int:
        moment = datetime.fromisoformat(now) if now else datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        idle_cutoff = (moment - timedelta(minutes=max(idle_minutes, 0))).isoformat()
        cur = self._execute(
            "DELETE FROM auth_sessions WHERE expires_at <= ? OR last_seen_at <= ?",
            (moment.isoformat(), idle_cutoff),
        )
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

    def add_grant(self, grant: PermissionGrant) -> None:
        self._execute(
            "INSERT INTO grants (subject, subject_type, corpus_id, data_level) VALUES (?,?,?,?)",
            (grant.subject, grant.subject_type, grant.corpus_id, grant.data_level.value),
        )

    def save_grant(self, grant: PermissionGrant) -> bool:
        """幂等保存授权条目：等价条目已存在时不重复插入。

        grants 表无唯一约束，无法用 ON CONFLICT 去重；这里在同一把连接锁内
        先查后插，保证引导期幂等（T0-3 匿名公开级 grant 预置）。
        返回是否实际新增了条目。
        """
        with self._lock:
            try:
                exists = self._conn.execute(
                    "SELECT 1 FROM grants WHERE subject=? AND subject_type=? "
                    "AND corpus_id=? AND data_level=? LIMIT 1",
                    (
                        grant.subject,
                        grant.subject_type,
                        grant.corpus_id,
                        grant.data_level.value,
                    ),
                ).fetchone()
                if exists:
                    return False
                self._conn.execute(
                    "INSERT INTO grants (subject, subject_type, corpus_id, data_level) "
                    "VALUES (?,?,?,?)",
                    (
                        grant.subject,
                        grant.subject_type,
                        grant.corpus_id,
                        grant.data_level.value,
                    ),
                )
                self._conn.commit()
                return True
            except sqlite3.Error as exc:  # pragma: no cover - 防御性包装
                raise ProviderError(f"SQLite 操作失败：{exc}") from exc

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
        """写入审计事件并延伸 SHA-256 哈希链（按 rowid 顺序）。

        使用 ``BEGIN IMMEDIATE`` 先取得写锁再读取链尾，确保多进程/多连接下
        “读链尾 + 插入 + 更新链头”在同一事务内完成，避免并发分叉。
        """
        with self._lock:
            try:
                if self._conn.in_transaction:
                    self._conn.commit()
                self._conn.execute("BEGIN IMMEDIATE")
                rows = self._conn.execute(
                    "SELECT hash FROM audit_events ORDER BY rowid DESC LIMIT 1"
                ).fetchall()
                prev_hash = rows[0]["hash"] if rows else ""
                digest = _audit_hash(
                    event_id=event.id,
                    ts=event.ts,
                    user_id=event.user_id,
                    action=event.action,
                    resource=event.resource,
                    detail=event.detail,
                    outcome=event.outcome,
                    prev_hash=prev_hash,
                )
                cursor = self._conn.execute(
                    """INSERT INTO audit_events
                       (id, ts, user_id, action, resource, detail, outcome, prev_hash, hash)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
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
                self._conn.execute(
                    "INSERT INTO audit_chain_head (id, last_rowid, last_hash) "
                    "VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                    "last_rowid = excluded.last_rowid, last_hash = excluded.last_hash",
                    (cursor.lastrowid, digest),
                )
                self._conn.commit()
            except sqlite3.Error as exc:  # pragma: no cover - 防御性包装
                self._conn.rollback()
                raise ProviderError(f"审计写入失败：{exc}") from exc

    def verify_audit_chain(self) -> bool:
        """按 rowid 重算哈希链，返回是否完整（篡改/断裂为 False）。"""
        return self.audit_chain_status()[0]

    def audit_chain_status(self) -> tuple[bool, str]:
        """校验审计哈希链并返回 (是否完整, 说明)。

        首条记录的 prev_hash 允许指向已被保留期清理的历史（无法锚定），
        但仍会校验其自身哈希；其后每条必须与前一条哈希衔接。最后再用
        ``audit_chain_head`` 锚点核对末条 rowid/哈希，检测尾部截断。
        """
        rows = self._query(
            "SELECT rowid, id, ts, user_id, action, resource, detail, outcome, "
            "prev_hash, hash FROM audit_events ORDER BY rowid"
        )
        prev_hash = ""
        for index, row in enumerate(rows):
            if index > 0 and row["prev_hash"] != prev_hash:
                return False, f"审计链断裂：事件 {row['id']} 的 prev_hash 不匹配"
            expected = _audit_hash(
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
            "SELECT last_rowid, last_hash FROM audit_chain_head WHERE id = 1"
        )
        if not head_rows:
            return False, "缺少审计链头锚点，无法确认完整性"
        head = head_rows[0]
        if not rows:
            if head["last_rowid"]:
                return False, "审计事件为空但链头非空，疑似被清空"
            return True, "审计链完整（0 条）"
        last = rows[-1]
        if last["rowid"] != head["last_rowid"] or last["hash"] != head["last_hash"]:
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
            clauses.append("user_id = ?")
            params.append(user_id)
        if action:
            clauses.append("action = ?")
            params.append(action)
        if since:
            clauses.append("ts >= ?")
            params.append(since)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(limit, 1))
        rows = self._query(
            f"SELECT * FROM audit_events {where} ORDER BY ts DESC LIMIT ?", params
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
        cur = self._execute("DELETE FROM audit_events WHERE ts < ?", (cutoff,))
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
