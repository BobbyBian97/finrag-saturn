"""ui/api_client：超时覆盖与管理端长任务（重建）契约。"""
from __future__ import annotations

import httpx

from finrag_saturn.config import Settings
from finrag_saturn.ui import api_client


class _Response:
    status_code = 200

    def json(self):
        return {"ok": True}


def test_api_request_accepts_explicit_timeout(monkeypatch) -> None:
    settings = Settings(env="dev", storage_backend="local", timeout=60.0)
    captured: dict = {}

    def fake_request(method, url, **kwargs):
        captured.update(kwargs)
        return _Response()

    monkeypatch.setattr(httpx, "request", fake_request)
    status, payload = api_client.api_request(
        settings, "POST", "/api/v1/index/rebuild", timeout=600.0
    )
    assert (status, payload) == (200, {"ok": True})
    assert captured["timeout"] == 600.0


def test_api_request_defaults_to_settings_timeout(monkeypatch) -> None:
    settings = Settings(env="dev", storage_backend="local", timeout=42.0)
    captured: dict = {}

    def fake_request(method, url, **kwargs):
        captured.update(kwargs)
        return _Response()

    monkeypatch.setattr(httpx, "request", fake_request)
    api_client.api_request(settings, "GET", "/healthz")
    assert captured["timeout"] == 42.0
