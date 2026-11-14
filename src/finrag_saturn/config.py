"""配置：Settings 数据类 + FINRAG_ 前缀环境变量解析。零框架依赖（NF-07/NF-08）。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields

_PREFIX = "FINRAG_"

# 等保三级/网络安全法最低审计留存：180 天；配置层强制，禁止调低。
AUDIT_RETENTION_MIN_DAYS = 180

_INT_FIELDS = frozenset({
    "embedding_dim",
    "embedding_batch_size",
    "chunk_size",
    "chunk_overlap",
    "top_k",
    "candidate_k",
    "rrf_k",
    "max_context_chars",
    "max_history_messages",
    "audit_retention_days",
    "server_port",
    "max_retries",
    "auth_session_hours",
    "auth_idle_minutes",
    "auth_max_failures",
    "auth_lock_minutes",
    "password_rotation_days",
})
_FLOAT_FIELDS = frozenset({"refusal_min_score", "timeout"})
_BOOL_FIELDS = frozenset({"embedding_enable", "rerank_enable", "trust_proxy"})


@dataclass(frozen=True)
class Settings:
    """全量运行配置。默认值与 .env.example 一致。"""

    env: str = "dev"
    data_dir: str = "data"
    db_path: str = "data/finrag.db"

    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    chat_model: str = "gpt-4o-mini"

    embedding_enable: bool = True
    embedding_base_url: str = ""  # 留空复用 base_url
    embedding_api_key: str = ""  # 留空复用 api_key
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 1536
    embedding_batch_size: int = 32

    rerank_enable: bool = False
    rerank_model: str = ""

    chunk_size: int = 800
    chunk_overlap: int = 120
    top_k: int = 5
    candidate_k: int = 30
    rrf_k: int = 60
    max_context_chars: int = 8000
    max_history_messages: int = 10
    refusal_min_score: float = 0.0

    auth_mode: str = "local"  # local | sso（TQ-6）
    audit_retention_days: int = 180
    disclaimer_text: str = "由 AI 生成，仅供参考，以原文为准"

    # 认证与会话（等保三级；.env.example 注明的下限不得调低）
    auth_session_hours: int = 8
    auth_idle_minutes: int = 30
    auth_max_failures: int = 5
    auth_lock_minutes: int = 30
    password_rotation_days: int = 90
    trust_proxy: bool = False  # 仅反向代理可信时开启，用于解析 X-Forwarded-For
    admin_password: str = field(default="", repr=False)  # 仅首次引导 admin 账号

    server_host: str = "127.0.0.1"
    server_port: int = 8000
    api_base_url: str = "http://127.0.0.1:8000"
    timeout: float = 60.0
    max_retries: int = 3

    def __post_init__(self) -> None:
        if self.audit_retention_days < AUDIT_RETENTION_MIN_DAYS:
            raise ValueError(
                "FINRAG_AUDIT_RETENTION_DAYS 不得低于 "
                f"{AUDIT_RETENTION_MIN_DAYS} 天（等保三级审计留存要求）"
            )

    @classmethod
    def from_env(cls) -> Settings:
        """从 FINRAG_ 前缀环境变量构造；未设置项取默认值。"""
        values: dict[str, object] = {}
        for f in fields(cls):
            raw = os.environ.get(_PREFIX + f.name.upper())
            if raw is None or raw == "":
                continue
            if f.name in _BOOL_FIELDS:
                values[f.name] = raw.strip().lower() in {"1", "true", "yes", "on"}
            elif f.name in _INT_FIELDS:
                values[f.name] = int(raw)
            elif f.name in _FLOAT_FIELDS:
                values[f.name] = float(raw)
            else:
                values[f.name] = raw
        return cls(**values)  # type: ignore[arg-type]
