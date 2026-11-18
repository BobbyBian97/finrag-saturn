"""T2a 基线：PG 全量 schema（对等 SqliteStore._SCHEMA + 审计显式 seq）。

Revision ID: t2a0001
Revises:
Create Date: 2026-11-18

与 SQLite 的差异（有意为之）：
- 无 vectors 表：PG 不存向量（方案 §6，T2b 由 Qdrant 承担）；
- chunks 增列 doc_version：切片写入时的文档版本快照（幂等补偿/查询侧过滤）；
- audit_events / messages / auth_sessions / password_history / grants 使用
  BIGINT GENERATED ALWAYS AS IDENTITY 显式单调序（对等 SQLite rowid/自增 id）；
- audit_chain_head.last_seq 对应 SQLite last_rowid（链头锚点重锚定目标）；
- 布尔列用 BOOLEAN（SQLite 用 INTEGER 0/1，适配层互转）。
detail/meta/anchor/citations 一律 TEXT 存 JSON 原文（不用 JSONB，避免键序
规范化破坏审计哈希链）。
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "t2a0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("corpus_id", sa.Text, nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("source_uri", sa.Text, nullable=False),
        sa.Column("format", sa.Text, nullable=False),
        sa.Column("data_level", sa.Text, nullable=False),
        sa.Column("parse_status", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("meta", sa.Text, nullable=False, server_default="'{}'"),
        sa.Column("effective_date", sa.Text),
        sa.Column("expiry_date", sa.Text),
        sa.Column("created_by", sa.Text, nullable=False, server_default="''"),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.Column("file_id", sa.Text),
        sa.Column("sha256", sa.Text),
    )
    op.create_index("idx_documents_corpus", "documents", ["corpus_id"])
    op.create_index("idx_documents_source", "documents", ["corpus_id", "source_uri"])
    op.create_index("idx_documents_file", "documents", ["file_id"])

    op.create_table(
        "files",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("sha256", sa.Text, nullable=False),
        sa.Column("storage_backend", sa.Text, nullable=False),
        sa.Column("storage_key", sa.Text, nullable=False),
        sa.Column("original_name", sa.Text, nullable=False),
        sa.Column("content_type", sa.Text, nullable=False, server_default="''"),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("created_by", sa.Text, nullable=False, server_default="''"),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.UniqueConstraint("sha256", "storage_backend", name="uq_files_sha_backend"),
    )
    op.create_index("idx_files_sha", "files", ["sha256"])

    op.create_table(
        "chunks",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("doc_id", sa.Text, nullable=False),
        sa.Column("corpus_id", sa.Text, nullable=False),
        sa.Column("data_level", sa.Text, nullable=False),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("page", sa.Integer),
        sa.Column("section", sa.Text),
        sa.Column("anchor", sa.Text, nullable=False, server_default="'{}'"),
        sa.Column("is_table", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("vector_ref", sa.Text),
        # T2b：写入时文档版本快照，供查询侧按 doc version 过滤旧版本。
        sa.Column("doc_version", sa.Integer, nullable=False, server_default="1"),
    )
    op.create_index("idx_chunks_doc", "chunks", ["doc_id"])
    op.create_index("idx_chunks_corpus", "chunks", ["corpus_id"])

    op.create_table(
        "index_state",
        sa.Column("corpus_id", sa.Text, primary_key=True),
        sa.Column("doc_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("chunk_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("phase", sa.Text, nullable=False, server_default="'idle'"),
        sa.Column("updated_at", sa.Text),
    )

    op.create_table(
        "sessions",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("user_id", sa.Text, nullable=False),
        sa.Column("title", sa.Text, nullable=False, server_default="''"),
        sa.Column("created_at", sa.Text, nullable=False),
    )

    op.create_table(
        "messages",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("session_id", sa.Text, nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("citations", sa.Text, nullable=False, server_default="'[]'"),
        sa.Column("refused", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("latency_ms", sa.Float),
        sa.Column("created_at", sa.Text, nullable=False),
        # 插入序（对等 SQLite rowid）：history 按此排序。
        sa.Column(
            "seq",
            sa.BigInteger,
            sa.Identity(always=True),
            nullable=False,
        ),
    )
    op.create_index("idx_messages_session", "messages", ["session_id"])
    op.create_index("uq_messages_seq", "messages", ["seq"], unique=True)

    op.create_table(
        "users",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("username", sa.Text, nullable=False, unique=True),
        sa.Column("dept", sa.Text, nullable=False, server_default="''"),
        sa.Column("role", sa.Text, nullable=False, server_default="''"),
        sa.Column("disabled", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("password_hash", sa.Text, nullable=False, server_default="''"),
        sa.Column("password_changed_at", sa.Text),
        sa.Column("must_change_password", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("failed_attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("locked_until", sa.Text),
        sa.Column("last_login_at", sa.Text),
    )

    op.create_table(
        "password_history",
        sa.Column(
            "id", sa.BigInteger, sa.Identity(always=True), primary_key=True
        ),
        sa.Column("user_id", sa.Text, nullable=False),
        sa.Column("password_hash", sa.Text, nullable=False),
        sa.Column("changed_at", sa.Text, nullable=False),
    )
    op.create_index("idx_password_history_user", "password_history", ["user_id", "id"])

    op.create_table(
        "auth_sessions",
        sa.Column("token_hash", sa.Text, primary_key=True),
        sa.Column("user_id", sa.Text, nullable=False),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.Column("expires_at", sa.Text, nullable=False),
        sa.Column("last_seen_at", sa.Text, nullable=False),
        sa.Column("scope", sa.Text, nullable=False),
        # 插入序（对等 SQLite rowid）：prune keep-last 按此排序。
        sa.Column(
            "seq",
            sa.BigInteger,
            sa.Identity(always=True),
            nullable=False,
        ),
    )
    op.create_index("idx_auth_sessions_user", "auth_sessions", ["user_id"])
    op.create_index("uq_auth_sessions_seq", "auth_sessions", ["seq"], unique=True)

    op.create_table(
        "grants",
        sa.Column(
            "id", sa.BigInteger, sa.Identity(always=True), primary_key=True
        ),
        sa.Column("subject", sa.Text, nullable=False),
        sa.Column("subject_type", sa.Text, nullable=False),
        sa.Column("corpus_id", sa.Text, nullable=False),
        sa.Column("data_level", sa.Text, nullable=False),
    )

    op.create_table(
        "audit_events",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("ts", sa.Text, nullable=False),
        sa.Column("user_id", sa.Text, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("resource", sa.Text, nullable=False, server_default="''"),
        sa.Column("detail", sa.Text, nullable=False, server_default="'{}'"),
        sa.Column("outcome", sa.Text, nullable=False, server_default="'ok'"),
        sa.Column("prev_hash", sa.Text, nullable=False, server_default="''"),
        sa.Column("hash", sa.Text, nullable=False, server_default="''"),
        # 审计链显式单调序（对等 SQLite rowid）：ETL 以 OVERRIDING SYSTEM
        # VALUE 写入原 rowid，链校验/链头锚定均按 seq。
        sa.Column(
            "seq",
            sa.BigInteger,
            sa.Identity(always=True),
            nullable=False,
        ),
    )
    op.create_index("idx_audit_ts", "audit_events", ["ts"])
    op.create_index("idx_audit_user", "audit_events", ["user_id"])
    op.create_index("uq_audit_seq", "audit_events", ["seq"], unique=True)

    op.create_table(
        "audit_chain_head",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("last_seq", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("last_hash", sa.Text, nullable=False, server_default="''"),
        sa.CheckConstraint("id = 1", name="ck_audit_chain_head_singleton"),
    )


def downgrade() -> None:
    for table in (
        "audit_chain_head",
        "audit_events",
        "grants",
        "auth_sessions",
        "password_history",
        "users",
        "messages",
        "sessions",
        "index_state",
        "chunks",
        "files",
        "documents",
    ):
        op.drop_table(table)
