"""API 端到端（FRS-RA-003 8 章）：接入 → 问答 → 会话 → 审计 → 权限。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
)


class FakeChat:
    def __init__(self) -> None:
        self.reply = "营业收入为12.5亿元[1]，净利润为3.2亿元。"

    def chat(self, messages, *, stream: bool = False):
        return self.reply


@pytest.fixture()
def api(tmp_path):
    settings = Settings(
        db_path=str(tmp_path / "finrag.db"),
        data_dir=str(tmp_path / "data"),
        env="dev",
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
    )
    container = build_container(settings, chat=FakeChat(), embedder=None)
    app = create_app()
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        yield client, container, tmp_path
    container.store.close()


def _admin() -> dict[str, str]:
    return {"X-FinRAG-User": "admin"}


def _ingest(client: TestClient, tmp_path) -> str:
    path = tmp_path / "三季报.txt"
    path.write_text(_TEXT, encoding="utf-8")
    resp = client.post(
        "/api/v1/documents",
        json={
            "source_uri": str(path),
            "corpus_id": "research",
            "data_level": "internal",
        },
        headers=_admin(),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def test_healthz(api) -> None:
    client, _, _ = api
    assert client.get("/healthz").json() == {"status": "ok"}


def test_eval_still_501(api) -> None:
    client, _, _ = api
    assert client.post("/api/v1/eval/runs", headers=_admin()).status_code == 501


def test_ingest_ask_sessions_audit_flow(api) -> None:
    client, container, tmp_path = api
    document_id = _ingest(client, tmp_path)

    listed = client.get("/api/v1/documents", headers=_admin())
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [document_id]
    assert listed.json()[0]["parse_status"] == "indexed"

    stats = client.get("/api/v1/index/stats", headers=_admin()).json()
    assert stats[0]["corpus_id"] == "research" and stats[0]["chunk_count"] > 0

    quality = client.get(
        "/api/v1/documents/quality", params={"corpus_id": "research"}, headers=_admin()
    ).json()
    assert quality["total"] == 1 and quality["by_status"] == {"indexed": 1}

    ask = client.post(
        "/api/v1/qa/ask", json={"question": "营业收入是多少？"}, headers=_admin()
    )
    assert ask.status_code == 200, ask.text
    body = ask.json()
    assert body["refused"] is False
    assert body["answer"].startswith("营业收入为12.5亿元[1]")
    assert len(body["citations"]) == 1
    assert body["citations"][0]["title"] == "三季报"
    assert body["disclaimer"]

    session = client.post("/api/v1/qa/sessions", json={"title": "投研"}, headers=_admin())
    assert session.status_code == 200
    session_id = session.json()["id"]
    follow = client.post(
        f"/api/v1/qa/sessions/{session_id}/messages",
        json={"question": "净利润是多少？"},
        headers=_admin(),
    )
    assert follow.status_code == 200 and follow.json()["session_id"] == session_id

    messages = client.get(
        f"/api/v1/qa/sessions/{session_id}/messages", headers=_admin()
    ).json()
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[1]["citations"][0]["doc_id"] == document_id

    own_sessions = client.get("/api/v1/qa/sessions", headers=_admin()).json()
    assert [item["id"] for item in own_sessions] == [session_id]

    events = client.get("/api/v1/audit/events", headers=_admin()).json()
    actions = {event["action"] for event in events}
    assert {"DOC_UPLOAD", "QUERY", "ANSWER", "AUDIT_VIEW"} <= actions

    rebuilt = client.post(
        "/api/v1/index/rebuild", json={"corpus_id": "research"}, headers=_admin()
    )
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["chunk_count"] > 0

    assert (
        client.delete(f"/api/v1/documents/{document_id}", headers=_admin()).status_code == 200
    )
    assert client.get("/api/v1/documents", headers=_admin()).json() == []
    assert client.get(
        f"/api/v1/documents/{document_id}/status", headers=_admin()
    ).status_code == 404

    session_deleted = client.delete(f"/api/v1/qa/sessions/{session_id}", headers=_admin())
    assert session_deleted.json() == {"deleted": True}


def test_unknown_user_has_no_access(api) -> None:
    client, _, tmp_path = api
    document_id = _ingest(client, tmp_path)
    hacker = {"X-FinRAG-User": "hacker"}

    assert client.get("/api/v1/documents", headers=hacker).json() == []
    assert (
        client.get(f"/api/v1/documents/{document_id}/status", headers=hacker).status_code == 403
    )
    assert (
        client.post(
            "/api/v1/documents",
            json={"source_uri": "x.txt", "corpus_id": "research"},
            headers=hacker,
        ).status_code
        == 403
    )
    assert client.get("/api/v1/audit/events", headers=hacker).status_code == 403
    assert (
        client.get(
            "/api/v1/documents/quality", params={"corpus_id": "research"}, headers=hacker
        ).status_code
        == 403
    )

    ask = client.post("/api/v1/qa/ask", json={"question": "营业收入是多少？"}, headers=hacker)
    assert ask.status_code == 200
    assert ask.json()["refused"] is True
    assert ask.json()["refusal_reason"] == "no_evidence"


def test_api_error_mapping(api) -> None:
    client, container, tmp_path = api
    admin = _admin()

    unsupported = client.post(
        "/api/v1/documents",
        json={"source_uri": "x.ofd", "corpus_id": "research"},
        headers=admin,
    )
    assert unsupported.status_code == 400
    assert unsupported.json()["code"] == "UnsupportedFormatError"

    assert client.get("/api/v1/documents/missing/status", headers=admin).status_code == 404
    assert client.delete("/api/v1/documents/missing", headers=admin).status_code == 404

    session = client.post("/api/v1/qa/sessions", json={"title": "私有"}, headers=admin)
    session_id = session.json()["id"]
    other = {"X-FinRAG-User": "hacker"}
    assert (
        client.get(f"/api/v1/qa/sessions/{session_id}/messages", headers=other).status_code
        == 403
    )
