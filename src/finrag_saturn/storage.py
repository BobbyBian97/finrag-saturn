"""SQLite persistence for documents, chunks, and embeddings."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from .errors import StorageError
from .models import Chunk, ChunkDraft, Document

_SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    file_type TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    text TEXT NOT NULL,
    heading TEXT,
    page INTEGER,
    sheet TEXT,
    row_start INTEGER,
    row_end INTEGER,
    metadata TEXT NOT NULL DEFAULT '{}',
    UNIQUE(document_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS idx_chunks_document ON chunks(document_id);

CREATE TABLE IF NOT EXISTS embeddings (
    chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_embeddings_model ON embeddings(model);

CREATE TABLE IF NOT EXISTS index_meta (
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
INSERT OR IGNORE INTO index_meta(key, value) VALUES ('chunk_revision', 0);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_dump(value: dict[str, Any] | None) -> str:
    return json.dumps(value or {}, ensure_ascii=False, default=str)


def _json_load(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _serialize_vector(vector: Sequence[float]) -> bytes:
    array = np.asarray(vector, dtype=np.float64)
    if array.ndim != 1 or array.size == 0:
        raise StorageError("向量必须是一维非空数组")
    if not np.all(np.isfinite(array)):
        raise StorageError("向量包含 NaN 或无穷大")
    norm = float(np.linalg.norm(array))
    if norm == 0.0:
        raise StorageError("向量不能是零向量")
    normalized = (array / norm).astype("<f4")
    return normalized.tobytes()


def _deserialize_vector(blob: bytes, dim: int) -> np.ndarray | None:
    vector = np.frombuffer(blob, dtype="<f4")
    if vector.size != dim:
        return None
    return vector.astype(np.float64)


class Storage:
    """Local SQLite-backed knowledge store.

    Connections are short-lived so the store is safe to use from multiple
    Streamlit script threads. Writes are serialized with an in-process lock in
    addition to SQLite's own locking.
    """

    def __init__(self, db_path: Path | str, *, timeout: float = 30.0) -> None:
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._timeout = timeout
        self._write_lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path), timeout=self._timeout)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        try:
            with self._connection() as connection:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version > _SCHEMA_VERSION:
                    raise StorageError(
                        f"数据库 schema 版本 {version} 高于当前支持的 {_SCHEMA_VERSION}"
                    )
                connection.executescript(_SCHEMA)
                connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        except sqlite3.Error as exc:
            raise StorageError(f"无法初始化数据库 {self.db_path}：{exc}") from exc

    def get_chunk_revision(self) -> int:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM index_meta WHERE key = 'chunk_revision'"
            ).fetchone()
        return int(row["value"]) if row else 0

    def find_document_by_source(self, source_path: str) -> Document | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM documents WHERE source_path = ?", (source_path,)
            ).fetchone()
            if row is None:
                return None
            chunk_count = connection.execute(
                "SELECT COUNT(*) FROM chunks WHERE document_id = ?", (row["id"],)
            ).fetchone()[0]
        return self._document_from_row(row, int(chunk_count))

    def _bump_revision(self, connection: sqlite3.Connection) -> None:
        connection.execute(
            "UPDATE index_meta SET value = value + 1 WHERE key = 'chunk_revision'"
        )

    def upsert_document(
        self,
        *,
        source_path: str,
        title: str,
        file_type: str,
        content_hash: str,
        size_bytes: int,
        metadata: dict[str, Any] | None,
        chunks: Sequence[ChunkDraft],
        embeddings: Sequence[Sequence[float]] | None,
        embedding_model: str | None,
    ) -> tuple[Document, bool]:
        """Insert or replace a document. Returns ``(document, changed)``.

        If the stored content hash is unchanged, no write occurs and
        ``changed`` is ``False``. Embeddings must align with chunks.
        """
        if not chunks:
            raise StorageError("文档没有可写入的文本块")
        if embeddings is not None:
            if embedding_model is None:
                raise StorageError("写入向量时必须提供 embedding_model")
            if len(embeddings) != len(chunks):
                raise StorageError("向量数量与文本块数量不一致")

        serialized = (
            [_serialize_vector(vector) for vector in embeddings]
            if embeddings is not None
            else None
        )
        if serialized is not None:
            dimensions = {len(blob) // 4 for blob in serialized}
            if len(dimensions) != 1:
                raise StorageError("所有文本块的向量维度必须一致")
        now = _utc_now()

        with self._write_lock, self._connection() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT * FROM documents WHERE source_path = ?", (source_path,)
                ).fetchone()

                if existing and existing["content_hash"] == content_hash:
                    chunk_count = connection.execute(
                        "SELECT COUNT(*) FROM chunks WHERE document_id = ?",
                        (existing["id"],),
                    ).fetchone()[0]
                    connection.rollback()
                    return self._document_from_row(existing, int(chunk_count)), False

                if existing:
                    document_id = int(existing["id"])
                    created_at = str(existing["created_at"])
                    connection.execute(
                        """
                        UPDATE documents
                        SET title = ?, file_type = ?, content_hash = ?, size_bytes = ?,
                            updated_at = ?, metadata = ?
                        WHERE id = ?
                        """,
                        (
                            title,
                            file_type,
                            content_hash,
                            size_bytes,
                            now,
                            _json_dump(metadata),
                            document_id,
                        ),
                    )
                    connection.execute(
                        "DELETE FROM chunks WHERE document_id = ?", (document_id,)
                    )
                    changed = True
                else:
                    cursor = connection.execute(
                        """
                        INSERT INTO documents(
                            source_path, title, file_type, content_hash, size_bytes,
                            created_at, updated_at, metadata
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            source_path,
                            title,
                            file_type,
                            content_hash,
                            size_bytes,
                            now,
                            now,
                            _json_dump(metadata),
                        ),
                    )
                    document_id = int(cursor.lastrowid)
                    created_at = now
                    changed = True

                chunk_ids: list[int] = []
                for index, draft in enumerate(chunks):
                    cursor = connection.execute(
                        """
                        INSERT INTO chunks(
                            document_id, chunk_index, text, heading, page, sheet,
                            row_start, row_end, metadata
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            document_id,
                            index,
                            draft.text,
                            draft.heading,
                            draft.page,
                            draft.sheet,
                            draft.row_start,
                            draft.row_end,
                            _json_dump(draft.metadata),
                        ),
                    )
                    chunk_ids.append(int(cursor.lastrowid))

                if serialized is not None and embedding_model is not None:
                    dim = len(serialized[0]) // 4  # float32 bytes
                    for chunk_id, blob in zip(chunk_ids, serialized):
                        connection.execute(
                            """
                            INSERT INTO embeddings(chunk_id, model, dim, vector)
                            VALUES (?, ?, ?, ?)
                            """,
                            (chunk_id, embedding_model, dim, blob),
                        )

                self._bump_revision(connection)
                connection.commit()

                document = Document(
                    id=document_id,
                    source_path=source_path,
                    title=title,
                    file_type=file_type,
                    content_hash=content_hash,
                    size_bytes=size_bytes,
                    created_at=created_at,
                    updated_at=now,
                    chunk_count=len(chunks),
                    metadata=dict(metadata or {}),
                )
                return document, changed
            except StorageError:
                connection.rollback()
                raise
            except sqlite3.Error as exc:
                connection.rollback()
                raise StorageError(f"写入文档失败：{exc}") from exc

    def _document_from_row(
        self, row: sqlite3.Row, chunk_count: int = 0
    ) -> Document:
        return Document(
            id=int(row["id"]),
            source_path=str(row["source_path"]),
            title=str(row["title"]),
            file_type=str(row["file_type"]),
            content_hash=str(row["content_hash"]),
            size_bytes=int(row["size_bytes"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            chunk_count=chunk_count,
            metadata=_json_load(row["metadata"]),
        )

    def list_documents(self) -> list[Document]:
        query = """
            SELECT d.*, COUNT(c.id) AS chunk_count
            FROM documents d
            LEFT JOIN chunks c ON c.document_id = d.id
            GROUP BY d.id
            ORDER BY d.updated_at DESC, d.id DESC
        """
        with self._connection() as connection:
            rows = connection.execute(query).fetchall()
        return [
            self._document_from_row(row, int(row["chunk_count"])) for row in rows
        ]

    def delete_document(self, document_id: int) -> bool:
        with self._write_lock, self._connection() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    "DELETE FROM documents WHERE id = ?", (document_id,)
                )
                if cursor.rowcount == 0:
                    connection.rollback()
                    return False
                self._bump_revision(connection)
                connection.commit()
                return True
            except sqlite3.Error as exc:
                connection.rollback()
                raise StorageError(f"删除文档失败：{exc}") from exc

    def list_chunks(self) -> list[Chunk]:
        query = """
            SELECT c.id, c.document_id, c.chunk_index, c.text, c.heading, c.page,
                   c.sheet, c.row_start, c.row_end, c.metadata,
                   d.source_path, d.title
            FROM chunks c
            JOIN documents d ON d.id = c.document_id
            ORDER BY c.id
        """
        with self._connection() as connection:
            rows = connection.execute(query).fetchall()
        return [
            Chunk(
                id=int(row["id"]),
                document_id=int(row["document_id"]),
                chunk_index=int(row["chunk_index"]),
                text=str(row["text"]),
                heading=row["heading"],
                page=row["page"],
                sheet=row["sheet"],
                row_start=row["row_start"],
                row_end=row["row_end"],
                metadata=_json_load(row["metadata"]),
                source_path=str(row["source_path"]),
                title=str(row["title"]),
            )
            for row in rows
        ]

    def load_embeddings(self, model: str) -> dict[int, np.ndarray]:
        query = "SELECT chunk_id, dim, vector FROM embeddings WHERE model = ?"
        with self._connection() as connection:
            rows = connection.execute(query, (model,)).fetchall()
        embeddings: dict[int, np.ndarray] = {}
        for row in rows:
            vector = _deserialize_vector(row["vector"], int(row["dim"]))
            if vector is not None:
                embeddings[int(row["chunk_id"])] = vector
        return embeddings

    def stats(self) -> dict[str, Any]:
        with self._connection() as connection:
            documents = connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            chunks = connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            embedding_rows = connection.execute(
                "SELECT model, COUNT(*) AS count FROM embeddings GROUP BY model"
            ).fetchall()
        try:
            db_size = self.db_path.stat().st_size
        except OSError:
            db_size = 0
        return {
            "documents": int(documents),
            "chunks": int(chunks),
            "embeddings": sum(int(row["count"]) for row in embedding_rows),
            "embedding_models": {
                str(row["model"]): int(row["count"]) for row in embedding_rows
            },
            "db_path": str(self.db_path),
            "db_size_bytes": int(db_size),
        }

    def close(self) -> None:
        """Kept for symmetry; connections are short-lived."""
