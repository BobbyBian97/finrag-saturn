"""API 端到端（FRS-RA-003 8 章）：接入 → 问答 → 会话 → 审计 → 权限。

管理端端点仅接受三员 Bearer 完整会话；问答/会话端点接受问答端账号
（analyst/guest）Bearer 会话，并保留旧请求头回退（TQ-6 前）。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import finrag_saturn.api.deps as deps_module
from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.types import DataLevel, PermissionGrant, User

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
)
PASSWORD = "Str0ng-Passw0rd!"


class FakeChat:
    def __init__(self) -> None:
        self.reply = "营业收入为12.5亿元[1]，净利润为3.2亿元。"

    def chat(self, messages, *, stream: bool = False):
        return self.reply


def _login(client: TestClient, username: str, *, client_kind: str = "admin") -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": PASSWORD, "client": client_kind},
    )
    assert response.status_code == 200, response.text
    return response.json()["token"]


@pytest.fixture()
def api(tmp_path):
    settings = Settings(
        db_path=str(tmp_path / "finrag.db"),
        data_dir=str(tmp_path / "data"),
        env="dev",
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
        storage_backend="local",
    )
    container = build_container(settings, chat=FakeChat(), embedder=None)
    container.store.save_user(User(id="auditor", username="auditor", role="auditor"))
    container.store.set_password("admin", hash_password(PASSWORD))
    container.store.set_password("auditor", hash_password(PASSWORD))
    # 问答端账号（analyst）：与三员互斥，用于问答/会话端点。
    container.store.save_user(User(id="qa1", username="qa1", role="analyst"))
    container.store.set_password("qa1", hash_password(PASSWORD))
    for level in (DataLevel.PUBLIC, DataLevel.INTERNAL):
        container.store.save_grant(
            PermissionGrant(
                subject="analyst",
                subject_type="role",
                corpus_id="*",
                data_level=level,
            )
        )
    # 授权器快照在 build_container 时读取；测试补授权后同步刷新。
    container.authorizer.grants = container.store.list_grants()
    app = create_app()
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        tokens = {
            "admin": {"Authorization": f"Bearer {_login(client, 'admin')}"},
            "auditor": {"Authorization": f"Bearer {_login(client, 'auditor')}"},
            "qa": {
                "Authorization": f"Bearer {_login(client, 'qa1', client_kind='qa')}"
            },
        }
        yield client, container, tmp_path, tokens
    container.store.close()


def _admin(tokens: dict[str, dict[str, str]]) -> dict[str, str]:
    return tokens["admin"]


def _qa(tokens: dict[str, dict[str, str]]) -> dict[str, str]:
    return tokens["qa"]


def _auditor(tokens: dict[str, dict[str, str]]) -> dict[str, str]:
    return tokens["auditor"]


def _ingest(client: TestClient, tmp_path, tokens) -> str:
    path = tmp_path / "三季报.txt"
    path.write_text(_TEXT, encoding="utf-8")
    resp = client.post(
        "/api/v1/documents",
        json={
            "source_uri": str(path),
            "corpus_id": "research",
            "data_level": "internal",
        },
        headers=_admin(tokens),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def test_healthz(api) -> None:
    client, _, _, _ = api
    assert client.get("/healthz").json() == {"status": "ok"}


def test_eval_validation_and_rbac(api) -> None:
    client, _, _, tokens = api
    empty = client.post(
        "/api/v1/eval/runs", json={"cases": []}, headers=_admin(tokens)
    )
    assert empty.status_code == 422
    denied = client.post(
        "/api/v1/eval/runs",
        json={"cases": [{"question": "q"}]},
        headers=_auditor(tokens),
    )
    assert denied.status_code == 403


def test_document_patch_updates_validity_and_audits(api) -> None:
    client, container, tmp_path, tokens = api
    document_id = _ingest(client, tmp_path, tokens)
    before = container.store.get_document(document_id)
    assert before is not None
    patched = client.patch(
        f"/api/v1/documents/{document_id}",
        json={"effective_date": "2020-01-01", "expiry_date": "2030-01-01"},
        headers=_admin(tokens),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["effective_date"] == "2020-01-01"
    assert patched.json()["expiry_date"] == "2030-01-01"
    doc = container.store.get_document(document_id)
    assert doc is not None and doc.expiry_date == "2030-01-01"
    # 日期更新不得触碰 version/status（并发重接入/删除竞态保护）。
    assert doc.version == before.version
    assert doc.parse_status == before.parse_status
    assert container.store.update_document_dates(
        "missing-doc", effective_date=None, expiry_date=None
    ) is False

    bad_date = client.patch(
        f"/api/v1/documents/{document_id}",
        json={"expiry_date": "not-a-date"},
        headers=_admin(tokens),
    )
    assert bad_date.status_code == 400
    unsupported = client.patch(
        f"/api/v1/documents/{document_id}",
        json={"data_level": "public"},
        headers=_admin(tokens),
    )
    assert unsupported.status_code == 400
    denied = client.patch(
        f"/api/v1/documents/{document_id}",
        json={"expiry_date": "2030-01-01"},
        headers=_auditor(tokens),
    )
    assert denied.status_code == 403
    assert container.store.query(action="DOC_UPDATE", limit=10)


def test_ingest_ask_sessions_audit_flow(api) -> None:
    client, container, tmp_path, tokens = api
    document_id = _ingest(client, tmp_path, tokens)

    listed = client.get("/api/v1/documents", headers=_admin(tokens))
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [document_id]
    assert listed.json()[0]["parse_status"] == "indexed"

    stats = client.get("/api/v1/index/stats", headers=_admin(tokens)).json()
    assert stats[0]["corpus_id"] == "research" and stats[0]["chunk_count"] > 0

    quality = client.get(
        "/api/v1/documents/quality",
        params={"corpus_id": "research"},
        headers=_admin(tokens),
    ).json()
    assert quality["total"] == 1 and quality["by_status"] == {"indexed": 1}
    # 质量报告属于系统管理业务，审计员无权查看。
    assert (
        client.get(
            "/api/v1/documents/quality",
            params={"corpus_id": "research"},
            headers=_auditor(tokens),
        ).status_code
        == 403
    )

    ask = client.post(
        "/api/v1/qa/ask", json={"question": "营业收入是多少？"}, headers=_qa(tokens)
    )
    assert ask.status_code == 200, ask.text
    body = ask.json()
    assert body["refused"] is False
    assert body["answer"].startswith("营业收入为12.5亿元[1]")
    assert len(body["citations"]) == 1
    assert body["citations"][0]["title"] == "三季报"
    chunk_id = body["citations"][0]["chunk_id"]
    assert chunk_id
    preview = client.get(
        f"/api/v1/documents/{document_id}/chunks/{chunk_id}",
        headers=_qa(tokens),
    )
    assert preview.status_code == 200, preview.text
    assert "营业收入" in preview.json()["text"]
    assert preview.json()["doc_id"] == document_id
    chunks = client.get(
        f"/api/v1/documents/{document_id}/chunks",
        params={"limit": 5},
        headers=_admin(tokens),
    )
    assert chunks.status_code == 200, chunks.text
    assert chunks.json() and chunks.json()[0]["chunk_id"] == chunk_id
    client.cookies.jar.clear()
    assert (
        client.get(
            f"/api/v1/documents/{document_id}/chunks/{chunk_id}"
        ).status_code
        in {401, 403}
    )
    assert body["disclaimer"]

    session = client.post(
        "/api/v1/qa/sessions", json={"title": "投研"}, headers=_qa(tokens)
    )
    assert session.status_code == 200
    session_id = session.json()["id"]
    follow = client.post(
        f"/api/v1/qa/sessions/{session_id}/messages",
        json={"question": "净利润是多少？"},
        headers=_qa(tokens),
    )
    assert follow.status_code == 200 and follow.json()["session_id"] == session_id

    messages = client.get(
        f"/api/v1/qa/sessions/{session_id}/messages", headers=_qa(tokens)
    ).json()
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[1]["citations"][0]["doc_id"] == document_id

    own_sessions = client.get("/api/v1/qa/sessions", headers=_qa(tokens)).json()
    assert [item["id"] for item in own_sessions] == [session_id]

    events = client.get("/api/v1/audit/events", headers=_auditor(tokens)).json()
    actions = {event["action"] for event in events}
    assert {"DOC_UPLOAD", "QUERY", "ANSWER", "AUDIT_VIEW"} <= actions

    rebuilt = client.post(
        "/api/v1/index/rebuild", json={"corpus_id": "research"}, headers=_admin(tokens)
    )
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["chunk_count"] > 0

    assert (
        client.delete(
            f"/api/v1/documents/{document_id}", headers=_admin(tokens)
        ).status_code
        == 200
    )
    assert client.get("/api/v1/documents", headers=_admin(tokens)).json() == []
    assert (
        client.get(
            f"/api/v1/documents/{document_id}/status", headers=_admin(tokens)
        ).status_code
        == 404
    )

    session_deleted = client.delete(
        f"/api/v1/qa/sessions/{session_id}", headers=_qa(tokens)
    )
    assert session_deleted.json() == {"deleted": True}


def test_unknown_user_has_no_access(api) -> None:
    client, _, tmp_path, tokens = api
    document_id = _ingest(client, tmp_path, tokens)
    # T0-4 起 login 下发 finrag_session Cookie 且 deps 会兜底解析；
    # 本用例验证「未认证」访问，先清空测试客户端 Cookie 罐以免继承登录会话。
    client.cookies.jar.clear()
    hacker = {"X-FinRAG-User": "hacker"}

    # 管理端端点不再信任请求头，未携带 Bearer 一律 401。
    for response in (
        client.get("/api/v1/documents", headers=hacker),
        client.get(f"/api/v1/documents/{document_id}/status", headers=hacker),
        client.post(
            "/api/v1/documents",
            json={"source_uri": "x.txt", "corpus_id": "research"},
            headers=hacker,
        ),
        client.get("/api/v1/audit/events", headers=hacker),
        client.get(
            "/api/v1/documents/quality",
            params={"corpus_id": "research"},
            headers=hacker,
        ),
        client.get("/api/v1/index/stats", headers=hacker),
    ):
        assert response.status_code == 401

    ask = client.post("/api/v1/qa/ask", json={"question": "营业收入是多少？"}, headers=hacker)
    assert ask.status_code == 200
    assert ask.json()["refused"] is True
    assert ask.json()["refusal_reason"] == "no_evidence"


def test_api_error_mapping(api) -> None:
    client, container, tmp_path, tokens = api
    admin = _admin(tokens)

    unsupported = client.post(
        "/api/v1/documents",
        json={"source_uri": "x.ofd", "corpus_id": "research"},
        headers=admin,
    )
    assert unsupported.status_code == 400
    assert unsupported.json()["code"] == "UnsupportedFormatError"

    assert client.get("/api/v1/documents/missing/status", headers=admin).status_code == 404
    assert client.delete("/api/v1/documents/missing", headers=admin).status_code == 404

    session = client.post(
        "/api/v1/qa/sessions", json={"title": "私有"}, headers=_qa(tokens)
    )
    session_id = session.json()["id"]
    # 登录会下发 finrag_session Cookie，deps 在无 Authorization 时兜底解析；
    # 本用例验证「他人」身份，先清空 Cookie 罐以免继承属主会话。
    client.cookies.jar.clear()
    other = {"X-FinRAG-User": "hacker"}
    assert (
        client.get(f"/api/v1/qa/sessions/{session_id}/messages", headers=other).status_code
        == 403
    )


def test_ask_with_foreign_session_id_denied(api) -> None:
    """/qa/ask 携带他人 session_id 必须拒绝（IDOR，e2e SES-08）。

    会话端点早有属主校验，但单轮问答入口曾直接把消息写入他人会话——
    修复后 ask/stream 与 sessions 端点共用 ensure_session_owner。
    """
    client, _, _, tokens = api
    qa = _qa(tokens)
    session = client.post("/api/v1/qa/sessions", json={"title": "私有"}, headers=qa)
    session_id = session.json()["id"]

    # 登录会下发 finrag_session Cookie，deps 在无 Authorization 时兜底解析；
    # 先清空 Cookie 罐，确保下面的请求真正以「他人」身份发出。
    client.cookies.jar.clear()
    other = {"X-FinRAG-User": "hacker"}
    hijack = client.post(
        "/api/v1/qa/ask",
        json={"question": "营业收入是多少？", "session_id": session_id},
        headers=other,
    )
    assert hijack.status_code == 403
    assert hijack.json()["code"] == "PermissionDeniedError"

    # 非属主的流式入口同样拒绝。
    with client.stream(
        "POST",
        "/api/v1/qa/stream",
        json={"question": "营业收入是多少？", "session_id": session_id},
        headers=other,
    ) as response:
        assert response.status_code == 403

    # 会话历史保持 0 条：越权请求未留下任何写入。
    messages = client.get(
        f"/api/v1/qa/sessions/{session_id}/messages", headers=qa
    ).json()
    assert messages == []

    # 未知会话 id 在 ask 通道上仍表现为 404（与 sessions 端点一致）。
    missing = client.post(
        "/api/v1/qa/ask",
        json={"question": "营业收入是多少？", "session_id": "no-such-session"},
        headers=qa,
    )
    assert missing.status_code == 404


def test_eval_api_runs_lists_and_enforces_sysadmin(api) -> None:
    client, container, _, tokens = api
    payload = {
        "cases": [
            {
                "question": "营业收入是多少？",
                "expected_doc_ids": [],
                "expect_refusal": True,
            }
        ],
        "mode": "full",
        "top_k": 3,
    }
    created = client.post(
        "/api/v1/eval/runs", json=payload, headers=_admin(tokens)
    )
    assert created.status_code == 200, created.text
    run = created.json()
    assert run["case_count"] == 1
    assert run["metrics"]["refusal_accuracy"] == 1.0

    listed = client.get("/api/v1/eval/runs", headers=_admin(tokens))
    assert listed.status_code == 200
    assert listed.json()[0]["id"] == run["id"]

    detail = client.get(
        f"/api/v1/eval/runs/{run['id']}", headers=_admin(tokens)
    )
    assert detail.status_code == 200 and detail.json()["results"]

    denied = client.post(
        "/api/v1/eval/runs", json=payload, headers=_qa(tokens)
    )
    assert denied.status_code == 403


def test_get_container_caches_even_if_recover_fails(monkeypatch) -> None:
    """启动恢复失败（如 Valkey 不可达）不得让 API 永久无法构建容器。"""
    from types import SimpleNamespace

    class _Runner:
        def recover(self) -> None:
            raise RuntimeError("Valkey 不可达")

    fake = SimpleNamespace(ingest_runner=_Runner())
    monkeypatch.setattr(deps_module, "_container", None)
    monkeypatch.setattr(deps_module, "build_container", lambda: fake)

    assert deps_module.get_container() is fake
    assert deps_module.get_container() is fake
