"""T3 3a：users.totp_secret 应用层 AES-256-GCM 加密（enc:v1:）。

Revision ID: t3t0002
Revises: t3t0001
Create Date: 2026-11-21

目的：把存量明文 totp_secret 原地加密为 ``enc:v1:`` 密文格式（应用层
SecretBox：AES-256-GCM、随机 12B nonce）。加密后库内不再持有可离线
伪造动态码的明文密钥；主密钥 FINRAG_TOTP_ENC_KEY 由 .env/age 备份管理。

- 幂等：仅 SELECT ``totp_secret IS NOT NULL AND NOT LIKE 'enc:v1:%'`` 的
  行，已加密行跳过，可重复执行；
- 单事务：online 模式下整个 upgrade 在一个事务里（env.py begin_transaction），
  任一行失败全部回滚，不留半迁移态；
- 缺钥 fail-closed：解析不到 FINRAG_TOTP_ENC_KEY（环境变量优先，其次
  cwd/.env）立即中止，绝不写明文/跳过；
- offline 模式（--sql）不支持数据往返迁移，显式报错；
- downgrade 不可逆：密文无法在不持钥且不落明文的前提下批量还原，
  保留密钥即保留可用性，回退需求走「新钥重绑」流程。

⚠ 运维边界：生产库 finrag_saturn 绝不在开发过程中执行；上线随部署统一
执行（先 alembic upgrade head）。执行后必须确认 .env 的 FINRAG_TOTP_ENC_KEY
已随 age 备份出机（缺此钥则恢复后 TOTP 全体失效）。
"""
from __future__ import annotations

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = "t3t0002"
down_revision: str | None = "t3t0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SELECT_PLAINTEXT = sa.text(
    "SELECT id, totp_secret FROM users "
    "WHERE totp_secret IS NOT NULL AND totp_secret NOT LIKE 'enc:v1:%'"
)
_UPDATE_ONE = sa.text(
    "UPDATE users SET totp_secret = :sealed WHERE id = :user_id"
)


def _load_enc_key() -> bytes:
    """主密钥解析：环境变量优先，其次 cwd/.env（load_app_settings 语义）。

    缺钥中止（fail-closed）；解析/长度非法抛 SecretBoxError。密钥原文
    绝不进日志/异常消息。
    """
    from finrag_saturn.core.security.secret_box import load_key

    raw = os.environ.get("FINRAG_TOTP_ENC_KEY", "").strip()
    if not raw:
        from finrag_saturn.config import load_app_settings

        raw = load_app_settings().totp_enc_key
    if not raw:
        raise SystemExit(
            "t3t0002 中止：未找到 FINRAG_TOTP_ENC_KEY（openssl rand -base64 32，"
            "存放于 .env）。缺钥不迁移——加密后库内密文缺钥不可用。"
        )
    return load_key(raw)


def upgrade() -> None:
    if context.is_offline_mode():
        raise SystemExit(
            "t3t0002 需要在线数据迁移（读行→应用层加密封装→回写），"
            "不支持 --sql offline 模式"
        )
    from finrag_saturn.core.security.secret_box import SecretBox

    box = SecretBox(_load_enc_key())
    bind = op.get_bind()
    rows = bind.execute(_SELECT_PLAINTEXT).fetchall()
    if not rows:
        return
    for row in rows:
        bind.execute(
            _UPDATE_ONE,
            {"sealed": box.seal(row.totp_secret), "user_id": row.id},
        )


def downgrade() -> None:
    raise SystemExit(
        "t3t0002 downgrade 不可逆：密文无法在不落明文的前提下批量还原。"
        "回退需求请走「保留主密钥 + 用户重新绑定」流程。"
    )
