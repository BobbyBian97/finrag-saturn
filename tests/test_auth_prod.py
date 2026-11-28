"""T0-3/T0-4 身份矩阵与登录 Cookie（prod fail-closed / dev 回退；TestClient 级）。

覆盖：prod 伪造身份头 403、匿名仅剩无 session 单轮问答（401 面）、匿名
公开级授权引导、登录 Cookie 属性与兜底解析、dev X-FinRAG-User 回退不回归。
全部用临时 SQLite + dependency_overrides，无网络/无 LLM。
"""
from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import (
    ANONYMOUS_ROLE,
    SESSION_COOKIE_NAME,
    get_container,
)
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.types import DataLevel, PermissionGrant, User

PASSWORD = "Str0ng-Passw0rd!"
# 3a：测试用 TOTP 加密主密钥（prod 档配置校验必填；仅测试值）。
_TEST_TOTP_ENC_KEY = base64.b64encode(b"A" * 32).decode()


class NoLLMChat:
    """拒答路径不应触达 LLM；一旦被调用即让用例失败。"""

    def chat(self, messages, *, stream: bool = False):
        raise AssertionError("拒答路径不应调用 LLM")


def _settings(tmp_path, env: str, **overrides) -> Settings:
    # 3a：prod 档必须持 TOTP 加密主密钥（Settings 校验 fail-closed）。
    if env == "prod":
        overrides.setdefault("totp_enc_key", _TEST_TOTP_ENC_KEY)
    return Settings(
        db_path=str(tmp_path / f"finrag-{env}.db"),
        data_dir=str(tmp_path / "data"),
        env=env,
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
        storage_backend="local",
        **overrides,
    )


def _make_api(tmp_path, *, env: str):
    settings = _settings(tmp_path, env)
    container = build_container(settings, chat=NoLLMChat(), embedder=None)
    container.store.save_user(User(id="admin", username="admin", role="sysadmin"))
    container.store.save_user(User(id="alice", username="alice", role="analyst"))
    container.store.set_password("admin", hash_password(PASSWORD))
    app = create_app(settings=settings)
    app.dependency_overrides[get_container] = lambda: container
    return TestClient(app), container


def _login(
    client: TestClient,
    username: str = "admin",
    password: str = PASSWORD,
    *,
    headers: dict[str, str] | None = None,
):
    return client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=headers,
    )


@pytest.fixture()
def prod(tmp_path):
    client, container = _make_api(tmp_path, env="prod")
    with client:
        yield client, container
    container.store.close()


@pytest.fixture()
def dev(tmp_path):
    client, container = _make_api(tmp_path, env="dev")
    with client:
        yield client, container
    container.store.close()


# ---------------------------------------------------------------------------
# prod：伪造身份头 / 匿名边界
# ---------------------------------------------------------------------------


def test_prod_forged_identity_header_rejected(prod) -> None:
    client, _ = prod
    forged = {"X-FinRAG-User": "admin"}
    assert (
        client.post(
            "/api/v1/qa/sessions", json={"title": "伪造"}, headers=forged
        ).status_code
        == 403
    )
    assert client.get("/api/v1/qa/sessions", headers=forged).status_code == 403
    assert (
        client.post(
            "/api/v1/qa/ask", json={"question": "伪造"}, headers=forged
        ).status_code
        == 403
    )
    # 管理端本就不信任身份头：无 Bearer 一律 401（Bearer-only，与 403 分流）。
    assert client.get("/api/v1/documents", headers=forged).status_code == 401


def test_prod_anonymous_requires_login_for_sessions(prod) -> None:
    client, _ = prod
    assert (
        client.post("/api/v1/qa/sessions", json={"title": "匿名"}).status_code == 401
    )
    assert client.get("/api/v1/qa/sessions").status_code == 401
    assert (
        client.post(
            "/api/v1/qa/ask",
            json={"question": "匿名", "session_id": "00000000-0000-0000-0000-000000000000"},
        ).status_code
        == 401
    )


def test_prod_anonymous_single_turn_ask_still_works(prod) -> None:
    client, _ = prod
    response = client.post("/api/v1/qa/ask", json={"question": ""})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["refused"] is True
    assert body["refusal_reason"] == "no_evidence"
    assert body["citations"] == []
    assert body["disclaimer"]


def test_prod_management_endpoints_require_bearer(prod) -> None:
    client, _ = prod
    assert client.get("/api/v1/documents").status_code == 401
    assert client.get("/api/v1/index/stats").status_code == 401
    login = _login(client)
    assert login.status_code == 200, login.text
    token = login.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/documents", headers=headers).status_code == 200


def test_prod_password_change_scope_blocked_on_qa(prod) -> None:
    client, container = prod
    container.store.save_user(User(id="first", username="first", role="sysadmin"))
    container.store.set_password(
        "first", hash_password(PASSWORD), must_change_password=True
    )
    login = _login(client, "first")
    assert login.status_code == 200
    assert login.json()["must_change_password"] is True
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    assert (
        client.post(
            "/api/v1/qa/ask", json={"question": "改密会话问答"}, headers=headers
        ).status_code
        == 403
    )


# ---------------------------------------------------------------------------
# T0-4：登录 Cookie（HttpOnly/SameSite；Authorization 优先，Cookie 兜底）
# ---------------------------------------------------------------------------


def test_login_cookie_attributes_and_fallback(prod) -> None:
    client, _ = prod
    login = _login(client)
    assert login.status_code == 200, login.text
    token = login.json()["token"]
    cookie = login.headers["set-cookie"]
    assert cookie.startswith(f"{SESSION_COOKIE_NAME}=")
    assert "httponly" in cookie.lower()
    assert "samesite=lax" in cookie.lower()
    assert "path=/" in cookie.lower()
    assert "secure" not in cookie.lower()  # http 直连不带 Secure

    # TestClient 会自动保管 Cookie；清空后单独验证 Cookie 兜底解析。
    client.cookies.jar.clear()
    cookie_only = {"Cookie": f"{SESSION_COOKIE_NAME}={token}"}
    assert (
        client.get("/api/v1/documents", headers=cookie_only).status_code == 200
    )
    # Authorization 存在但格式错误时不落入 Cookie 兜底（fail-closed）。
    bad = {"Cookie": f"{SESSION_COOKIE_NAME}={token}", "Authorization": "Basic abc"}
    assert client.get("/api/v1/documents", headers=bad).status_code == 401


def test_login_cookie_secure_behind_https_proxy_header(prod) -> None:
    client, _ = prod
    login = _login(client, headers={"X-Forwarded-Proto": "https"})
    assert login.status_code == 200
    assert "secure" in login.headers["set-cookie"].lower()


def test_logout_clears_cookie_and_revokes_token(prod) -> None:
    client, _ = prod
    login = _login(client)
    token = login.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    logout = client.post("/api/v1/auth/logout", headers=headers)
    assert logout.status_code == 200
    cleared = logout.headers["set-cookie"].lower()
    assert f"{SESSION_COOKIE_NAME}=" in cleared and "max-age=0" in cleared
    assert client.get("/api/v1/documents", headers=headers).status_code == 401


# ---------------------------------------------------------------------------
# dev：X-FinRAG-User 回退保持不回归（既有 e2e/联调通道）
# ---------------------------------------------------------------------------


def test_dev_header_fallback_unchanged(dev) -> None:
    client, container = dev
    forged_admin = {"X-FinRAG-User": "admin"}
    # 管理端在 dev 也已 Bearer-only（T0-3 前已收敛），身份头不被信任。
    assert client.get("/api/v1/documents", headers=forged_admin).status_code == 401
    # 问答端保留回退：alice / anonymous 均可匿名单轮问答。
    alice = client.post(
        "/api/v1/qa/ask", json={"question": ""}, headers={"X-FinRAG-User": "alice"}
    )
    assert alice.status_code == 200
    assert alice.json()["refused"] is True
    anonymous = client.post("/api/v1/qa/ask", json={"question": ""})
    assert anonymous.status_code == 200
    assert anonymous.json()["refused"] is True
    queries = container.store.query(action="QUERY", limit=10)
    assert len(queries) == 2
    assert {event.user_id for event in queries} == {"alice", "anonymous"}


def test_dependency_layer_denials_are_audited(dev) -> None:
    """角色跨端 403 必须写 AUTH_DENY（此前只有 authorizer 路径有审计）。"""
    client, container = dev
    container.store.set_password("alice", hash_password(PASSWORD))
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": PASSWORD, "client": "qa"},
    )
    token = login.json()["token"]
    response = client.get(
        "/api/v1/documents", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 403
    events = container.store.query(action="AUTH_DENY", limit=10)
    assert events and events[-1].user_id == "alice"
    assert events[-1].detail["reason"] == "management_role_denied"


def test_prod_spoofed_header_denial_is_audited(prod) -> None:
    client, container = prod
    response = client.post(
        "/api/v1/qa/ask",
        json={"question": ""},
        headers={"X-FinRAG-User": "admin"},
    )
    assert response.status_code == 403
    events = container.store.query(action="AUTH_DENY", limit=10)
    assert events and events[-1].detail["reason"] == "prod_identity_header_denied"


def test_dev_disabled_user_still_rejected(dev) -> None:
    client, container = dev
    container.store.save_user(
        User(id="frozen", username="frozen", role="analyst", disabled=True)
    )
    response = client.post(
        "/api/v1/qa/ask", json={"question": ""}, headers={"X-FinRAG-User": "frozen"}
    )
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# 匿名公开级授权：仅 prod 引导预置，且幂等
# ---------------------------------------------------------------------------


def _anon_grants(container):
    return [
        g
        for g in container.store.list_grants()
        if g.subject_type == "role" and g.subject == ANONYMOUS_ROLE
    ]


def test_prod_bootstrap_seeds_anonymous_grant_once(tmp_path) -> None:
    settings = _settings(tmp_path, "prod")
    container = build_container(settings, chat=NoLLMChat(), embedder=None)
    try:
        assert _anon_grants(container) == [
            PermissionGrant(
                subject=ANONYMOUS_ROLE,
                subject_type="role",
                corpus_id="*",
                data_level=DataLevel.PUBLIC,
            )
        ]
        # 授权器快照已包含匿名 grant：匿名身份可见全语料 public 级。
        anonymous = User(id=ANONYMOUS_ROLE, username=ANONYMOUS_ROLE, role=ANONYMOUS_ROLE)
        access = container.authorizer.access_filter(anonymous)
        assert access.allowed_corpuses == frozenset({"*"})
        assert access.allowed_levels == frozenset({DataLevel.PUBLIC})
        # 幂等：同库重复构建不重复插入。
        again = build_container(settings, chat=NoLLMChat(), embedder=None)
        try:
            assert len(_anon_grants(again)) == 1
        finally:
            again.store.close()
    finally:
        container.store.close()


def test_dev_and_test_env_do_not_seed_anonymous_grant(tmp_path) -> None:
    for env in ("dev", "development"):
        settings = _settings(tmp_path, env)
        container = build_container(settings, chat=NoLLMChat(), embedder=None)
        try:
            assert _anon_grants(container) == []
        finally:
            container.store.close()


def test_save_grant_idempotent_for_duplicates(tmp_path) -> None:
    settings = _settings(tmp_path, "dev")
    container = build_container(settings, chat=NoLLMChat(), embedder=None)
    store = container.store
    try:
        grant = PermissionGrant(
            subject="risk",
            subject_type="role",
            corpus_id="c",
            data_level=DataLevel.PUBLIC,
        )
        assert store.save_grant(grant) is True
        assert store.save_grant(grant) is False  # 等价条目不重复插入
        rows = [
            g
            for g in store.list_grants()
            if g.subject == "risk" and g.subject_type == "role"
        ]
        assert len(rows) == 1
        # 不同 data_level 视为不同条目。
        assert (
            store.save_grant(
                PermissionGrant(
                    subject="risk", subject_type="role", corpus_id="c",
                    data_level=DataLevel.INTERNAL,
                )
            )
            is True
        )
    finally:
        store.close()
