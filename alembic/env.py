"""Alembic 环境：DSN 解析（无任何硬编码凭据）+ baseline 迁移执行。

T2a 只做手写 baseline/演进迁移（不用 autogenerate diff）。
"""
from __future__ import annotations

import logging
import os
import sys

from alembic import context

# 独立运行 alembic 命令时保证 src 可导入（ini 的 prepend_sys_path 在
# programmatic 调用场景下不生效，双保险）。
_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_HERE, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

logger = logging.getLogger("alembic")


def _redact(dsn: str) -> str:
    from finrag_saturn.adapters.stores.pg_store import redact_dsn

    return redact_dsn(dsn)


def resolve_dsn() -> str:
    """按 ini 注释所列优先级解析目标 DSN；缺失即失败退出。"""
    xargs = context.get_x_argument(as_dictionary=True)
    dsn = xargs.get("dsn") or os.environ.get("FINRAG_TEST_PG_DSN") or os.environ.get(
        "FINRAG_PG_DSN"
    )
    if not dsn:
        try:
            from finrag_saturn.config import load_app_settings

            dsn = load_app_settings().pg_dsn
        except Exception as exc:  # noqa: BLE001 - 配置解析失败给出可操作指引
            logger.warning("读取 .env 中 FINRAG_PG_DSN 失败：%s", exc)
    if not dsn:
        raise SystemExit(
            "未找到 PG DSN：请设置 FINRAG_PG_DSN 或 alembic -x dsn=postgresql://..."
        )
    return dsn


def _sqlalchemy_url(dsn: str) -> str:
    """psycopg3 方言：postgresql:// → postgresql+psycopg://（SQLAlchemy 需要）。"""
    for prefix in ("postgresql://", "postgres://"):
        if dsn.startswith(prefix):
            return "postgresql+psycopg://" + dsn[len(prefix):]
    return dsn


def run_migrations_online(dsn: str) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    engine = create_engine(_sqlalchemy_url(dsn), poolclass=NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=None,
            dialect_name="postgresql",
            compare_type=False,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


def run_migrations_offline(dsn: str) -> None:
    from sqlalchemy import create_engine

    engine = create_engine(_sqlalchemy_url(dsn))
    context.configure(
        url=engine.url,
        target_metadata=None,
        literal_binds=True,
        dialect_name="postgresql",
        compare_type=False,
    )
    with context.begin_transaction():
        context.run_migrations()


def main() -> None:
    dsn = resolve_dsn()
    if context.is_offline_mode():
        logger.info("offline 模式，目标 %s", _redact(dsn))
        run_migrations_offline(dsn)
    else:
        logger.info("online 模式，目标 %s", _redact(dsn))
        run_migrations_online(dsn)


main()
