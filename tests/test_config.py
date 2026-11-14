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


def test_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINRAG_TOP_K", "7")
    monkeypatch.setenv("FINRAG_EMBEDDING_ENABLE", "false")
    monkeypatch.setenv("FINRAG_REFUSAL_MIN_SCORE", "0.35")
    monkeypatch.setenv("FINRAG_DISCLAIMER_TEXT", "测试声明")
    s = Settings.from_env()
    assert s.top_k == 7
    assert s.embedding_enable is False
    assert s.refusal_min_score == 0.35
    assert s.disclaimer_text == "测试声明"


def test_auth_defaults() -> None:
    s = Settings()
    assert s.auth_session_hours == 8
    assert s.auth_idle_minutes == 30
    assert s.auth_max_failures == 5
    assert s.auth_lock_minutes == 30
    assert s.password_rotation_days == 90
    assert s.trust_proxy is False
    assert s.admin_password == ""


def test_auth_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINRAG_AUTH_SESSION_HOURS", "4")
    monkeypatch.setenv("FINRAG_AUTH_IDLE_MINUTES", "15")
    monkeypatch.setenv("FINRAG_AUTH_MAX_FAILURES", "3")
    monkeypatch.setenv("FINRAG_AUTH_LOCK_MINUTES", "10")
    monkeypatch.setenv("FINRAG_PASSWORD_ROTATION_DAYS", "60")
    monkeypatch.setenv("FINRAG_TRUST_PROXY", "true")
    monkeypatch.setenv("FINRAG_ADMIN_PASSWORD", "Str0ng-Passw0rd!")
    s = Settings.from_env()
    assert s.auth_session_hours == 4
    assert s.auth_idle_minutes == 15
    assert s.auth_max_failures == 3
    assert s.auth_lock_minutes == 10
    assert s.password_rotation_days == 60
    assert s.trust_proxy is True
    assert s.admin_password == "Str0ng-Passw0rd!"


def test_admin_password_not_in_repr() -> None:
    s = Settings(admin_password="Super-Secret-123!")
    assert "Super-Secret-123!" not in repr(s)
