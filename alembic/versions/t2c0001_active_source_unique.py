"""T2c：documents 部分唯一索引（在飞同源唯一行）。

Revision ID: t2c0001
Revises: t2a0001
Create Date: 2026-11-18

目的：多 API 进程并发 ``prepare`` 同一 (corpus_id, source_uri) 时，库层保证
「同一来源至多一行 active（pending/parsing/indexing）接入」。终态（indexed/
failed）不参与唯一性：历史版本行与在飞新接入行可以并存（find_document_by_source
按 version DESC 取最新）。SQLite 没有部分索引需求（单进程 IngestRunner 去重），
本迁移仅作用于 PG。

幂等性：alembic_version 版本表保证已应用迁移不重复执行（测试 fixture 的
``command.upgrade(head)`` 在 head 时为 no-op）。
历史数据：若演练库存在违反约束的 active 重复行，本迁移会直接失败并如实
报错（duplicate key）；绝不静默删数据，清理由运维在演练库手工完成。
演练库 finrag_t2a 已核对：无违反行（2026-11-18）。
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "t2c0001"
down_revision: str | None = "t2a0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 与 ParseStatus 枚举值保持一致（types.py）；在飞 = 非终态。
_ACTIVE_STATUSES = "('pending','parsing','indexing')"


def upgrade() -> None:
    op.create_index(
        "uq_documents_active_source",
        "documents",
        ["corpus_id", "source_uri"],
        unique=True,
        postgresql_where=sa.text(f"parse_status IN {_ACTIVE_STATUSES}"),
    )


def downgrade() -> None:
    op.drop_index("uq_documents_active_source", table_name="documents")
