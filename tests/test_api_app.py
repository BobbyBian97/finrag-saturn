"""API 工厂：/healthz 可用（M0 验收），业务端点骨架期统一 501。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from finrag_saturn.api.app import create_app


def test_healthz() -> None:
    client = TestClient(create_app())
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_business_endpoints_return_501() -> None:
    client = TestClient(create_app())
    assert client.post("/api/v1/qa/ask", json={"question": "q"}).status_code == 501
    assert client.get("/api/v1/qa/sessions").status_code == 501
    assert client.get("/api/v1/documents").status_code == 501
    assert client.get("/api/v1/audit/events").status_code == 501
    assert client.post("/api/v1/eval/runs").status_code == 501


def test_user_header_dependency() -> None:
    client = TestClient(create_app())
    resp = client.post("/api/v1/qa/ask", json={"question": "q"}, headers={"X-FinRAG-User": "u1"})
    assert resp.status_code == 501  # 身份头被接受（不因缺头报 422）
