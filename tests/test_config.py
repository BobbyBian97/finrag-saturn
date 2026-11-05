from pathlib import Path

import pytest

from finrag_saturn.config import DEFAULT_BASE_URL, Settings
from finrag_saturn.errors import ConfigurationError


def test_default_settings() -> None:
    settings = Settings()
    assert settings.db_path == Path("data/finrag.db")
    assert settings.base_url == DEFAULT_BASE_URL
    assert settings.top_k == 5
    assert settings.enable_embeddings is True


def test_from_env_parses_values_and_hides_key() -> None:
    env = {
        "FINRAG_DB_PATH": "tmp/kb.db",
        "FINRAG_TOP_K": "7",
        "FINRAG_TIMEOUT": "12.5",
        "FINRAG_ENABLE_EMBEDDINGS": "false",
        "FINRAG_API_KEY": "super-secret",
        "FINRAG_CHAT_MODEL": "deepseek-chat",
    }
    settings = Settings.from_env(env)
    assert settings.db_path == Path("tmp/kb.db")
    assert settings.top_k == 7
    assert settings.timeout == 12.5
    assert settings.enable_embeddings is False
    assert settings.chat_model == "deepseek-chat"
    assert settings.api_key == "super-secret"
    assert "super-secret" not in repr(settings)


def test_invalid_overlap_rejected() -> None:
    with pytest.raises(ConfigurationError):
        Settings(chunk_size=100, chunk_overlap=100)


def test_invalid_candidate_k_rejected() -> None:
    with pytest.raises(ConfigurationError):
        Settings(top_k=10, candidate_k=5)


def test_invalid_boolean_env() -> None:
    with pytest.raises(ConfigurationError):
        Settings.from_env({"FINRAG_ENABLE_EMBEDDINGS": "maybe"})


def test_invalid_integer_env() -> None:
    with pytest.raises(ConfigurationError):
        Settings.from_env({"FINRAG_TOP_K": "many"})
