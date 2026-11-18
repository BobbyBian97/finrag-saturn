"""T2a 配置与装配门（不依赖真实 PG，默认全环境可跑）。"""
from __future__ import annotations

import pytest

from finrag_saturn.config import Settings


def test_store_backend_default_is_sqlite() -> None:
    settings = Settings()
    assert settings.store_backend == "sqlite"
    assert settings.pg_dsn == ""
    assert settings.pg_pool_min >= 1 and settings.pg_pool_max >= settings.pg_pool_min


def test_store_backend_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="FINRAG_STORE_BACKEND"):
        Settings(store_backend="mysql")


def test_postgres_requires_dsn_fail_closed() -> None:
    with pytest.raises(ValueError, match="FINRAG_PG_DSN"):
        Settings(store_backend="postgres", pg_dsn="")


def test_pool_bounds_validated() -> None:
    with pytest.raises(ValueError, match="PG_POOL_MIN"):
        Settings(pg_pool_min=0)
    with pytest.raises(ValueError, match="PG_POOL_MAX"):
        Settings(pg_pool_min=5, pg_pool_max=4)


def test_env_roundtrip_for_pg_fields(monkeypatch) -> None:
    monkeypatch.setenv("FINRAG_STORE_BACKEND", "postgres")
    monkeypatch.setenv("FINRAG_PG_DSN", "postgresql://finrag:pw@127.0.0.1:5432/db")
    monkeypatch.setenv("FINRAG_PG_POOL_MIN", "3")
    monkeypatch.setenv("FINRAG_PG_POOL_MAX", "12")
    settings = Settings.from_env()
    assert settings.store_backend == "postgres"
    assert settings.pg_dsn.endswith("/db")
    assert (settings.pg_pool_min, settings.pg_pool_max) == (3, 12)
    monkeypatch.setenv("FINRAG_PG_POOL_MAX", "2")
    with pytest.raises(ValueError):
        Settings.from_env()


def test_pg_dsn_not_reproduced_in_repr() -> None:
    secret = "postgresql://finrag:topsecret@127.0.0.1:5432/finrag_t2a"
    settings = Settings(store_backend="postgres", pg_dsn=secret)
    assert "topsecret" not in repr(settings)
