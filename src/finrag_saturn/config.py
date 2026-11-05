"""Runtime configuration for FinRAG Saturn."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ConfigurationError

DEFAULT_BASE_URL = "https://api.openai.com/v1"

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}


def _env_text(env: Mapping[str, str], name: str, default: str | None = None) -> str | None:
    value = env.get(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def _env_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = _env_text(env, name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} 必须是整数，当前值：{raw!r}") from exc


def _env_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = _env_text(env, name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} 必须是数字，当前值：{raw!r}") from exc


def _env_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = _env_text(env, name)
    if raw is None:
        return default
    normalized = raw.lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ConfigurationError(f"{name} 必须是布尔值（true/false），当前值：{raw!r}")


@dataclass(frozen=True)
class Settings:
    """Configuration shared by the library and the Streamlit UI.

    API keys are excluded from ``repr`` so they do not leak into logs.
    """

    db_path: Path = Path("data/finrag.db")
    chunk_size: int = 800
    chunk_overlap: int = 120
    top_k: int = 5
    candidate_k: int = 30
    rrf_k: int = 60
    max_context_chars: int = 8000
    embedding_batch_size: int = 32
    timeout: float = 60.0
    max_retries: int = 3
    base_url: str = DEFAULT_BASE_URL
    api_key: str | None = field(default=None, repr=False)
    chat_model: str = "gpt-4o-mini"
    embedding_model: str = "text-embedding-3-small"
    enable_embeddings: bool = True
    embedding_base_url: str | None = None
    embedding_api_key: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "db_path", Path(self.db_path).expanduser())
        if self.chunk_size < 100:
            raise ConfigurationError("chunk_size 不能小于 100")
        if not 0 <= self.chunk_overlap < self.chunk_size:
            raise ConfigurationError("chunk_overlap 必须满足 0 <= overlap < chunk_size")
        if self.top_k < 1:
            raise ConfigurationError("top_k 必须大于 0")
        if self.candidate_k < self.top_k:
            raise ConfigurationError("candidate_k 不能小于 top_k")
        if self.rrf_k < 1:
            raise ConfigurationError("rrf_k 必须大于 0")
        if self.max_context_chars < 200:
            raise ConfigurationError("max_context_chars 不能小于 200")
        if self.embedding_batch_size < 1:
            raise ConfigurationError("embedding_batch_size 必须大于 0")
        if self.timeout <= 0:
            raise ConfigurationError("timeout 必须大于 0")
        if self.max_retries < 0:
            raise ConfigurationError("max_retries 不能为负数")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Build settings from ``FINRAG_*`` environment variables."""
        source = os.environ if env is None else env
        return cls(
            db_path=Path(_env_text(source, "FINRAG_DB_PATH", "data/finrag.db") or "data/finrag.db"),
            chunk_size=_env_int(source, "FINRAG_CHUNK_SIZE", 800),
            chunk_overlap=_env_int(source, "FINRAG_CHUNK_OVERLAP", 120),
            top_k=_env_int(source, "FINRAG_TOP_K", 5),
            candidate_k=_env_int(source, "FINRAG_CANDIDATE_K", 30),
            rrf_k=_env_int(source, "FINRAG_RRF_K", 60),
            max_context_chars=_env_int(source, "FINRAG_MAX_CONTEXT_CHARS", 8000),
            embedding_batch_size=_env_int(source, "FINRAG_EMBEDDING_BATCH_SIZE", 32),
            timeout=_env_float(source, "FINRAG_TIMEOUT", 60.0),
            max_retries=_env_int(source, "FINRAG_MAX_RETRIES", 3),
            base_url=_env_text(source, "FINRAG_BASE_URL", DEFAULT_BASE_URL) or DEFAULT_BASE_URL,
            api_key=_env_text(source, "FINRAG_API_KEY"),
            chat_model=_env_text(source, "FINRAG_CHAT_MODEL", "gpt-4o-mini") or "gpt-4o-mini",
            embedding_model=_env_text(
                source, "FINRAG_EMBEDDING_MODEL", "text-embedding-3-small"
            )
            or "text-embedding-3-small",
            enable_embeddings=_env_bool(source, "FINRAG_ENABLE_EMBEDDINGS", True),
            embedding_base_url=_env_text(source, "FINRAG_EMBEDDING_BASE_URL"),
            embedding_api_key=_env_text(source, "FINRAG_EMBEDDING_API_KEY"),
        )
