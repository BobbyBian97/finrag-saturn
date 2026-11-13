"""配置：Settings 数据类 + FINRAG_ 前缀环境变量解析。零框架依赖（NF-07/NF-08）。"""
from __future__ import annotations

import os
from dataclasses import dataclass, fields

_PREFIX = "FINRAG_"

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
    "monitoring_slow_ms",
    "monitoring_max_traces",
    "monitoring_max_samples",
})
_FLOAT_FIELDS = frozenset(
    {"refusal_min_score", "timeout", "monitoring_sample_rate"}
)
_BOOL_FIELDS = frozenset({"embedding_enable", "rerank_enable", "monitoring_enable"})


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

    server_host: str = "127.0.0.1"
    server_port: int = 8000
    api_base_url: str = "http://127.0.0.1:8000"
    timeout: float = 60.0
    max_retries: int = 3

    # --- 链路监控（全链路追踪 / 指标 / 结构化日志）---
    monitoring_enable: bool = True  # 总开关：关闭后零埋点开销
    monitoring_log_level: str = "INFO"
    monitoring_log_format: str = "auto"  # auto | text | json（auto：dev 文本 / prod JSON）
    monitoring_log_file: str = ""  # 可选：额外落文件（生产建议）
    monitoring_sample_rate: float = -1.0  # 负数=按环境自动（dev 1.0 / prod 0.2）
    monitoring_slow_ms: int = 3000  # 慢请求/慢阶段告警阈值（毫秒）
    monitoring_max_traces: int = 500  # 内存保留的最近链路数
    monitoring_max_samples: int = 2000  # 每个指标保留的样本数（分位数）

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
