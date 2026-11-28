"""认证 API（等保三级）：登录/锁定/改密 scope/会话超时/登出/回退边界。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.security.audit import AuditAction
from finrag_saturn.core.security.password_policy import validate_password
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.services.auth_service import (
    LOGIN_ERROR_MESSAGE,
    SCOPE_FULL,
    SCOPE_PASSWORD_CHANGE,
    hash_token,
)
from finrag_saturn.types import AuthSession, User

PASSWORD = "Str0ng-Passw0rd!"
NEW_PASSWORD = "N3w-Str0ng-Passw0rd!"


class FakeChat:
    def chat(self, messages, *, stream: bool = False):
        return "ok"


def _seed_user(
    container,
    username: str,
    role: str,
    *,
    password: str = PASSWORD,
    must_change: bool = False,
) -> User:
    user = User(id=username, username=username, role=role)
    container.store.save_user(user)
    container.store.set_password(
        user.id, hash_password(password), must_change_password=must_change
    )
    return user


def _make_api(tmp_path, *, trust_proxy: bool = False):
    settings = Settings(
        db_path=str(tmp_path / "finrag.db"),
        data_dir=str(tmp_path / "data"),
        env="dev",
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
        storage_backend="local",
        trust_proxy=trust_proxy,
    )
    container = build_container(settings, chat=FakeChat(), embedder=None)
    _seed_user(container, "admin", "sysadmin")
    _seed_user(container, "sec1", "secadmin")
    _seed_user(container, "aud1", "auditor")
    app = create_app()
    app.dependency_overrides[get_container] = lambda: container
    return TestClient(app), container


@pytest.fixture()
def api(tmp_path):
    client, container = _make_api(tmp_path)
    with client:
        yield client, container
    container.store.close()


def _login(
    client: TestClient,
    username: str,
    password: str = PASSWORD,
    *,
    headers: dict[str, str] | None = None,
):
    return client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=headers,
    )


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _token(client: TestClient, username: str, password: str = PASSWORD) -> str:
    response = _login(client, username, password)
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _events(container, action: str):
    return container.store.query(action=action, limit=200)


def test_login_me_and_hashed_session_storage(api) -> None:
    client, container = api
    response = _login(
        client,
        "admin",
        headers={"User-Agent": "pytest-agent", "X-Forwarded-For": "203.0.113.9"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"token", "expires_at", "must_change_password", "user"}
    assert body["must_change_password"] is False
    assert set(body["user"]) == {
        "id",
        "username",
        "dept",
        "role",
        "disabled",
        "must_change_password",
        "locked",
        "locked_until",
        "last_login_at",
        "password_changed_at",
    }
    assert body["user"]["role"] == "sysadmin"
    assert body["user"]["last_login_at"] is not None

    token = body["token"]
    session = container.store.get_auth_session(hash_token(token))
    assert session is not None
    assert session.scope == SCOPE_FULL
    stored_hashes = {
        row["token_hash"] for row in container.store._query("SELECT token_hash FROM auth_sessions")
    }
    assert token not in stored_hashes and hash_token(token) in stored_hashes

    me = client.get("/api/v1/auth/me", headers=_auth(token))
    assert me.status_code == 200
    assert me.json() == body["user"]

    events = _events(container, AuditAction.AUTH_LOGIN)
    assert events and events[0].user_id == "admin"
    detail = events[0].detail
    assert detail["ip"] != "203.0.113.9"  # trust_proxy=False 时忽略 XFF
    assert detail["user_agent"] == "pytest-agent"


def test_login_failures_use_uniform_message(api) -> None:
    client, container = api
    _seed_user(container, "disabled1", "sysadmin")
    container.store.save_user(
        User(id="disabled1", username="disabled1", role="sysadmin", disabled=True)
    )

    for username, password in (
        ("admin", "Wr0ng-Passw0rd!"),
        ("no-such-user", PASSWORD),
        ("disabled1", PASSWORD),
    ):
        response = _login(client, username, password)
        assert response.status_code == 401
        assert response.json()["message"] == LOGIN_ERROR_MESSAGE

    assert _events(container, AuditAction.LOGIN_FAILED)
    assert _events(container, AuditAction.AUTH_LOGIN) == []


def test_lockout_and_automatic_expiry(api) -> None:
    client, container = api
    token = _token(client, "admin")
    for _ in range(5):
        assert _login(client, "admin", "Wr0ng-Passw0rd!").status_code == 401
    security = container.store.get_user_security("admin")
    assert security["failed_attempts"] == 5
    assert security["locked_until"] is not None
    assert _events(container, AuditAction.ACCOUNT_LOCKED)
    # 锁定即吊销既有会话。
    assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 401

    locked = _login(client, "admin")
    assert locked.status_code == 401
    assert locked.json()["message"] == LOGIN_ERROR_MESSAGE

    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    container.store.update_user_security("admin", locked_until=past)
    response = _login(client, "admin")
    assert response.status_code == 200, response.text
    security = container.store.get_user_security("admin")
    assert security["failed_attempts"] == 0 and security["locked_until"] is None


def test_role_not_allowed_returns_403(api) -> None:
    client, container = api
    _seed_user(container, "analyst1", "analyst")
    response = _login(client, "analyst1")
    assert response.status_code == 403
    events = _events(container, AuditAction.LOGIN_FAILED)
    assert any(event.detail.get("reason") == "role_not_allowed" for event in events)


def test_qa_client_allows_analyst_and_guest_only_on_qa(api) -> None:
    client, container = api
    _seed_user(container, "analyst1", "analyst")
    _seed_user(container, "visitor1", "guest")

    for username in ("analyst1", "visitor1"):
        response = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": PASSWORD, "client": "qa"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["token"]

    # 同一账号走管理端登录仍被角色策略拒绝（默认 client=admin）。
    denied = _login(client, "analyst1")
    assert denied.status_code == 403
    assert denied.json()["message"] == "该账号角色不允许登录管理端"


def test_qa_client_rejects_unknown_role(api) -> None:
    client, container = api
    _seed_user(container, "stranger1", "anonymous")
    response = client.post(
        "/api/v1/auth/login",
        json={"username": "stranger1", "password": PASSWORD, "client": "qa"},
    )
    assert response.status_code == 403
    assert response.json()["message"] == "该账号角色不允许登录问答端"


def test_management_roles_cannot_login_qa_end(api) -> None:
    """三员账号走问答端登录一律 403（互斥的另一半，见 qa_client 测试）。"""
    client, container = api
    for username in ("admin", "sec1", "aud1"):
        response = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": PASSWORD, "client": "qa"},
        )
        assert response.status_code == 403, response.text
        assert response.json()["message"] == "该账号角色不允许登录问答端"
    events = _events(container, AuditAction.LOGIN_FAILED)
    denied = [e for e in events if e.detail.get("reason") == "role_not_allowed"]
    assert denied and all(e.detail.get("client") == "qa" for e in denied)


def test_tokens_are_bound_to_their_end(api) -> None:
    """令牌跨端复用一律 403：角色隔离在 API 侧独立于登录入口生效。"""
    client, container = api
    _seed_user(container, "analyst1", "analyst")

    analyst = client.post(
        "/api/v1/auth/login",
        json={"username": "analyst1", "password": PASSWORD, "client": "qa"},
    )
    assert analyst.status_code == 200, analyst.text
    analyst_auth = _auth(analyst.json()["token"])
    for path in ("/api/v1/documents", "/api/v1/index/stats"):
        blocked = client.get(path, headers=analyst_auth)
        assert blocked.status_code == 403, blocked.text
        assert blocked.json()["detail"] == "该账号角色不允许访问管理端"

    admin_auth = _auth(_token(client, "admin"))
    ask = client.post(
        "/api/v1/qa/ask", json={"question": "营业收入是多少？"}, headers=admin_auth
    )
    assert ask.status_code == 403
    assert ask.json()["detail"] == "该账号角色不允许访问问答端"
    session = client.post(
        "/api/v1/qa/sessions", json={"title": "越端"}, headers=admin_auth
    )
    assert session.status_code == 403
    assert session.json()["detail"] == "该账号角色不允许访问问答端"

    # 每端自己的令牌在自己的端上照常可用。
    assert client.get("/api/v1/documents", headers=admin_auth).status_code == 200
    own_ask = client.post(
        "/api/v1/qa/ask", json={"question": "营业收入是多少？"}, headers=analyst_auth
    )
    assert own_ask.status_code == 200, own_ask.text


def test_password_change_scope_restriction_and_reenroll(api) -> None:
    client, container = api
    _seed_user(container, "first", "sysadmin", must_change=True)

    response = _login(client, "first")
    assert response.status_code == 200
    body = response.json()
    assert body["must_change_password"] is True
    token = body["token"]
    assert container.store.get_auth_session(hash_token(token)).scope == SCOPE_PASSWORD_CHANGE

    assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 403
    assert client.get("/api/v1/documents", headers=_auth(token)).status_code == 403

    change = client.post(
        "/api/v1/auth/change-password",
        json={"old_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(token),
    )
    assert change.status_code == 200 and change.json() == {"ok": True}
    assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 401
    assert _login(client, "first").status_code == 401

    relogin = _login(client, "first", NEW_PASSWORD)
    assert relogin.status_code == 200
    assert relogin.json()["must_change_password"] is False
    assert client.get(
        "/api/v1/auth/me", headers=_auth(relogin.json()["token"])
    ).status_code == 200
    assert _events(container, AuditAction.PASSWORD_CHANGE)[0].outcome == "ok"


def test_change_password_policy_and_history(api) -> None:
    client, container = api
    token = _token(client, "admin")
    change_url = "/api/v1/auth/change-password"

    wrong_old = client.post(
        change_url,
        json={"old_password": "Wr0ng-Passw0rd!", "new_password": NEW_PASSWORD},
        headers=_auth(token),
    )
    assert wrong_old.status_code == 400
    assert wrong_old.json()["message"] == "原密码不正确"

    too_short = client.post(
        change_url,
        json={"old_password": PASSWORD, "new_password": "Sh0rt!"},
        headers=_auth(token),
    )
    assert too_short.status_code == 400

    same = client.post(
        change_url,
        json={"old_password": PASSWORD, "new_password": PASSWORD},
        headers=_auth(token),
    )
    assert same.status_code == 400

    first_change = client.post(
        change_url,
        json={"old_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(token),
    )
    assert first_change.status_code == 200

    second_password = "An0ther-Str0ng-Pass!"
    assert validate_password(second_password, "admin") == []
    token = _token(client, "admin", NEW_PASSWORD)
    second_change = client.post(
        change_url,
        json={"old_password": NEW_PASSWORD, "new_password": second_password},
        headers=_auth(token),
    )
    assert second_change.status_code == 200

    token = _token(client, "admin", second_password)
    for reused in (PASSWORD, NEW_PASSWORD):
        response = client.post(
            change_url,
            json={"old_password": second_password, "new_password": reused},
            headers=_auth(token),
        )
        assert response.status_code == 400

    denied = [
        event
        for event in _events(container, AuditAction.PASSWORD_CHANGE)
        if event.outcome == "denied"
    ]
    assert denied


def test_idle_timeout_and_absolute_expiry(api) -> None:
    client, container = api
    token = _token(client, "admin")
    digest = hash_token(token)
    container.store.touch_auth_session(
        digest,
        last_seen_at=(datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat(),
    )
    assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 401
    assert container.store.get_auth_session(digest) is None

    token = _token(client, "admin")
    digest = hash_token(token)
    session = container.store.get_auth_session(digest)
    assert session is not None
    now = datetime.now(timezone.utc)
    container.store.save_auth_session(
        AuthSession(
            token_hash=digest,
            user_id=session.user_id,
            created_at=session.created_at,
            expires_at=(now - timedelta(minutes=1)).isoformat(),
            last_seen_at=now.isoformat(),
            scope=session.scope,
        )
    )
    assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 401


def test_logout_revokes_token_and_audits(api) -> None:
    client, container = api
    token = _token(client, "admin")
    response = client.post("/api/v1/auth/logout", headers=_auth(token))
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 401
    assert client.post("/api/v1/auth/logout", headers=_auth(token)).status_code == 401
    events = _events(container, AuditAction.AUTH_LOGOUT)
    assert events and events[0].user_id == "admin"


def test_invalid_bearer_never_falls_back_to_header(api) -> None:
    client, _ = api
    headers = {"X-FinRAG-User": "admin"}
    for authorization in ("Bearer bogus-token", "Token abc", "Bearer "):
        response = client.get(
            "/api/v1/documents", headers={**headers, "Authorization": authorization}
        )
        assert response.status_code == 401
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_management_endpoints_reject_header_identity(api) -> None:
    client, _ = api
    headers = {"X-FinRAG-User": "admin"}
    assert client.get("/api/v1/documents", headers=headers).status_code == 401
    assert client.get("/api/v1/index/stats", headers=headers).status_code == 401
    assert (
        client.get(
            "/api/v1/documents/quality",
            params={"corpus_id": "research"},
            headers=headers,
        ).status_code
        == 401
    )
    # 问答端在 TQ-6 统一身份前仍保留旧请求头回退。
    ask = client.post(
        "/api/v1/qa/ask",
        json={"question": "营业收入是多少？"},
        headers=headers,
    )
    assert ask.status_code == 200


def test_session_cap_keeps_newest_three(api) -> None:
    client, container = api
    tokens = [_token(client, "admin") for _ in range(4)]
    assert client.get("/api/v1/auth/me", headers=_auth(tokens[0])).status_code == 401
    for token in tokens[1:]:
        assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 200


def test_password_rotation_forces_change(api) -> None:
    client, container = api
    _seed_user(container, "rot", "sysadmin")
    stale = (datetime.now(timezone.utc) - timedelta(days=91)).isoformat()
    container.store.update_user_security("rot", password_changed_at=stale)

    response = _login(client, "rot")
    assert response.status_code == 200
    assert response.json()["must_change_password"] is True
    token = response.json()["token"]
    assert container.store.get_auth_session(hash_token(token)).scope == SCOPE_PASSWORD_CHANGE
    assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 403


def test_trust_proxy_uses_rightmost_forwarded_ip(tmp_path) -> None:
    client, container = _make_api(tmp_path, trust_proxy=True)
    with client:
        response = _login(
            client,
            "admin",
            headers={
                # 左侧是客户端可伪造值，最右一跳由可信代理追加，必须取最右。
                "X-Forwarded-For": "203.0.113.9, 198.51.100.7",
                "User-Agent": "edge-proxy",
            },
        )
        assert response.status_code == 200
        event = _events(container, AuditAction.AUTH_LOGIN)[0]
        assert event.detail["ip"] == "198.51.100.7"
        assert event.detail["user_agent"] == "edge-proxy"
    container.store.close()


def test_audit_chain_valid_after_auth_events(api) -> None:
    client, container = api
    _login(client, "admin", "Wr0ng-Passw0rd!")
    token = _token(client, "admin")
    client.post(
        "/api/v1/auth/change-password",
        json={"old_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(token),
    )
    ok, message = container.store.audit_chain_status()
    assert ok, message
    assert container.store.verify_audit_chain() is True
