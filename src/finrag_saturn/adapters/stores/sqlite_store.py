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

from finrag_saturn.core.exceptions import NotFoundError, ProviderError
from finrag_saturn.types import (
    AuditEvent,
    ChatMessage,
    Chunk,
    Citation,
    DataLevel,
    Document,
    IndexStats,
    ParseStatus,
    PermissionGrant,
    Session,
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
    disabled INTEGER NOT NULL DEFAULT 0
);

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
    outcome TEXT NOT NULL DEFAULT 'ok'
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_events(ts);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_events(user_id);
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
                version, meta, effective_date, expiry_date, created_by, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 corpus_id=excluded.corpus_id, title=excluded.title,
                 source_uri=excluded.source_uri, format=excluded.format,
                 data_level=excluded.data_level, parse_status=excluded.parse_status,
                 version=excluded.version, meta=excluded.meta,
                 effective_date=excluded.effective_date, expiry_date=excluded.expiry_date,
                 created_by=excluded.created_by""",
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
            ),
        )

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

    def list_users(self) -> list[User]:
        return [self._row_to_user(r) for r in self._query("SELECT * FROM users")]

    def add_grant(self, grant: PermissionGrant) -> None:
        self._execute(
            "INSERT INTO grants (subject, subject_type, corpus_id, data_level) VALUES (?,?,?,?)",
            (grant.subject, grant.subject_type, grant.corpus_id, grant.data_level.value),
        )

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
        self._execute(
            """INSERT INTO audit_events (id, ts, user_id, action, resource, detail, outcome)
               VALUES (?,?,?,?,?,?,?)""",
            (
                event.id,
                event.ts,
                event.user_id,
                event.action,
                event.resource,
                _dumps(event.detail),
                event.outcome,
            ),
        )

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
