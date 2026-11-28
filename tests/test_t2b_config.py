"""T2b 配置与装配门（不依赖真实引擎/PG，默认全环境可跑）。"""
from __future__ import annotations

import sys

import pytest

from finrag_saturn.config import Settings


def test_index_backend_default_is_local() -> None:
    settings = Settings()
    assert settings.index_backend == "local"
    assert settings.qdrant_url == "http://127.0.0.1:6333"
    assert settings.qdrant_collection == "finrag_chunks"
    assert settings.meili_url == "http://127.0.0.1:7700"
    assert settings.meili_index == "finrag_chunks"
    assert settings.qdrant_timeout > 0 and settings.qdrant_admin_timeout > 0
    assert settings.meili_timeout > 0


def test_index_backend_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="FINRAG_INDEX_BACKEND"):
        Settings(index_backend="cloud")


def test_distributed_requires_postgres_fact_source() -> None:
    # sqlite（默认）事实源：拒绝 distributed，且先于 embedding 校验报错。
    with pytest.raises(ValueError, match="仅支持.*postgres"):
        Settings(index_backend="distributed", embedding_enable=False)


def test_postgres_requires_distributed_index() -> None:
    """PG 事实源 + local 索引会静默丢向量/分数拒答，启动即拒绝。"""
    from finrag_saturn.bootstrap import build_container

    settings = Settings(
        env="dev",
        store_backend="postgres",
        pg_dsn="postgresql://u:p@127.0.0.1:1/db",
        index_backend="local",
        embedding_enable=False,
    )
    with pytest.raises(ValueError, match="INDEX_BACKEND=distributed"):
        build_container(settings, chat=object(), embedder=None)


def test_distributed_requires_embedding() -> None:
    with pytest.raises(ValueError, match="EMBEDDING_ENABLE"):
        Settings(
            store_backend="postgres",
            pg_dsn="postgresql://u:p@h/db",
            index_backend="distributed",
            embedding_enable=False,
        )
    # embedding 开启后 distributed 组合合法。
    Settings(
        store_backend="postgres",
        pg_dsn="postgresql://u:p@h/db",
        index_backend="distributed",
    )


def test_distributed_rejects_bad_engine_urls() -> None:
    common = {
        "store_backend": "postgres",
        "pg_dsn": "postgresql://u:p@h/db",
        "index_backend": "distributed",
    }
    with pytest.raises(ValueError, match="FINRAG_QDRANT_URL"):
        Settings(**common, qdrant_url="127.0.0.1:6333")
    with pytest.raises(ValueError, match="FINRAG_MEILI_URL"):
        Settings(**common, meili_url="ftp://127.0.0.1:7700")
    # 端点内联凭据不得进入错误回显。
    with pytest.raises(ValueError, match="不得包含用户名或密码"):
        Settings(**common, meili_url="http://user:pass@127.0.0.1:7700")


def test_distributed_requires_positive_timeouts() -> None:
    common = {
        "store_backend": "postgres",
        "pg_dsn": "postgresql://u:p@h/db",
        "index_backend": "distributed",
    }
    with pytest.raises(ValueError, match="必须为正数"):
        Settings(**common, qdrant_timeout=0)
    with pytest.raises(ValueError, match="必须为正数"):
        Settings(**common, meili_timeout=-1)
    with pytest.raises(ValueError, match="必须为正数"):
        Settings(**common, qdrant_admin_timeout=0)


def test_distributed_requires_named_resources() -> None:
    common = {
        "store_backend": "postgres",
        "pg_dsn": "postgresql://u:p@h/db",
        "index_backend": "distributed",
    }
    with pytest.raises(ValueError, match="不得为空"):
        Settings(**common, qdrant_collection="")
    with pytest.raises(ValueError, match="不得为空"):
        Settings(**common, meili_index="")


def test_env_roundtrip_for_t2b_fields(monkeypatch) -> None:
    monkeypatch.setenv("FINRAG_INDEX_BACKEND", "distributed")
    monkeypatch.setenv("FINRAG_STORE_BACKEND", "postgres")
    monkeypatch.setenv(
        "FINRAG_PG_DSN", "postgresql://finrag:pw@127.0.0.1:5432/finrag_t2a"
    )
    monkeypatch.setenv("FINRAG_QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("FINRAG_QDRANT_COLLECTION", "finrag_chunks")
    monkeypatch.setenv("FINRAG_QDRANT_TIMEOUT", "7")
    monkeypatch.setenv("FINRAG_QDRANT_ADMIN_TIMEOUT", "90")
    monkeypatch.setenv("FINRAG_MEILI_URL", "http://127.0.0.1:7700")
    monkeypatch.setenv("FINRAG_MEILI_MASTER_KEY", "master-key-value")
    monkeypatch.setenv("FINRAG_MEILI_INDEX", "finrag_chunks")
    monkeypatch.setenv("FINRAG_MEILI_TIMEOUT", "15")
    settings = Settings.from_env()
    assert settings.index_backend == "distributed"
    assert settings.qdrant_collection == "finrag_chunks"
    assert (settings.qdrant_timeout, settings.qdrant_admin_timeout) == (7.0, 90.0)
    assert settings.meili_index == "finrag_chunks" and settings.meili_timeout == 15.0
    assert settings.meili_master_key == "master-key-value"


def test_meili_master_key_not_reproduced_in_repr() -> None:
    secret = "test-fixture-api-key"
    settings = Settings(
        store_backend="postgres",
        pg_dsn="postgresql://u:p@h/db",
        index_backend="distributed",
        meili_master_key=secret,
    )
    assert secret not in repr(settings)


# ---- bootstrap 装配门 ----


class _NullEmbedder:
    """满足 EmbeddingProvider 的空实现（不发请求）。"""

    def embed_documents(self, texts):
        return [[0.0] for _ in texts]

    def embed_query(self, text):
        return [0.0]


class _NullStore:
    """_build_index 在引擎构造前不触 store；占位以满足签名。"""


def _distributed_settings() -> Settings:
    return Settings(
        store_backend="postgres",
        pg_dsn="postgresql://u:p@127.0.0.1:1/db",
        index_backend="distributed",
    )


def test_bootstrap_local_backend_unchanged(tmp_path) -> None:
    from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
    from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
    from finrag_saturn.bootstrap import _build_index

    store = SqliteStore(str(tmp_path / "finrag.db"))
    index = _build_index(Settings(), store, _NullEmbedder())
    assert isinstance(index, HybridIndex)


def test_bootstrap_distributed_requires_embedder() -> None:
    from finrag_saturn.bootstrap import _build_index
    from finrag_saturn.core.exceptions import ProviderError

    with pytest.raises(ProviderError, match="embedding"):
        _build_index(_distributed_settings(), _NullStore(), None)


def test_bootstrap_distributed_missing_sdk_fails_closed(monkeypatch) -> None:
    """缺 qdrant/meili 客户端：明确指引安装 .[search]，不让 import 崩应用。"""
    from finrag_saturn.bootstrap import _build_index
    from finrag_saturn.core.exceptions import ProviderError

    monkeypatch.setitem(sys.modules, "qdrant_client", None)
    with pytest.raises(ProviderError, match=r"\.\[search\]"):
        _build_index(_distributed_settings(), _NullStore(), _NullEmbedder())
    monkeypatch.setitem(sys.modules, "qdrant_client", None)
    monkeypatch.setitem(sys.modules, "meilisearch", None)
    with pytest.raises(ProviderError, match="search"):
        _build_index(_distributed_settings(), _NullStore(), _NullEmbedder())
