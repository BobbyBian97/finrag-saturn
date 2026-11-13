"""配置：默认值与环境变量覆盖解析。"""
from __future__ import annotations

import pytest

from finrag_saturn.config import Settings


def test_defaults() -> None:
    s = Settings.from_env()
    assert s.top_k == 5
    assert s.rrf_k == 60
    assert s.embedding_enable is True
    assert s.rerank_enable is False
    assert s.auth_mode == "local"
    assert s.audit_retention_days == 180
    assert s.monitoring_enable is True
    assert s.monitoring_log_format == "auto"
    assert s.monitoring_sample_rate == -1.0
    assert s.monitoring_slow_ms == 3000


def test_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINRAG_TOP_K", "7")
    monkeypatch.setenv("FINRAG_EMBEDDING_ENABLE", "false")
    monkeypatch.setenv("FINRAG_REFUSAL_MIN_SCORE", "0.35")
    monkeypatch.setenv("FINRAG_DISCLAIMER_TEXT", "测试声明")
    monkeypatch.setenv("FINRAG_MONITORING_ENABLE", "false")
    monkeypatch.setenv("FINRAG_MONITORING_SLOW_MS", "1500")
    monkeypatch.setenv("FINRAG_MONITORING_SAMPLE_RATE", "0.25")
    s = Settings.from_env()
    assert s.top_k == 7
    assert s.embedding_enable is False
    assert s.refusal_min_score == 0.35
    assert s.disclaimer_text == "测试声明"
    assert s.monitoring_enable is False
    assert s.monitoring_slow_ms == 1500
    assert s.monitoring_sample_rate == 0.25
