"""T3：users 表 TOTP 双因素列（RFC 6238）。

Revision ID: t3t0001
Revises: t2c0001
Create Date: 2026-11-20

目的：管理端 sysadmin/secadmin 灰度启用 TOTP 双因素登录（默认
FINRAG_TOTP_ENABLE=false）。新增四列：

- totp_secret        base32 密钥（明文落库：项目无既有加密设施，不自创
                     弱加密；泄露该列须同时持有持续口令才可伪造动态码）；
- totp_enabled       绑定是否已验证启用（verify 成功后置真）；
- totp_confirmed_at  启用时间（审计展示）；
- totp_last_step     重放防护锚点（单调推进；同一步的码只接受一次）。

兼容性：全部可空/带默认值，不迁移任何存量数据行（默认未启用）。
API 读取这些列仅发生在开关开启后的登录门与 /auth/totp/* 端点：
未升级 schema 且开关保持 false 的库，行为与现状完全一致。

⚠ 运维边界：生产库 finrag_saturn 绝不在开发过程中执行本迁移；上线
随部署统一执行（先 alembic upgrade head，再开启 FINRAG_TOTP_ENABLE）。
SQLite 路径由 SqliteStore._migrate_schema 幂等补列，不经过本文件。
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "t3t0001"
down_revision: str | None = "t2c0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("totp_secret", sa.Text, nullable=True))
    op.add_column(
        "users",
        sa.Column(
            "totp_enabled",
            sa.Boolean,
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column("users", sa.Column("totp_confirmed_at", sa.Text, nullable=True))
    op.add_column("users", sa.Column("totp_last_step", sa.BigInteger, nullable=True))


def downgrade() -> None:
    op.drop_column("users", "totp_last_step")
    op.drop_column("users", "totp_confirmed_at")
    op.drop_column("users", "totp_enabled")
    op.drop_column("users", "totp_secret")
