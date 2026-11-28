"""用户管理 API（三权分立）：权限分离、临时密码、保护规则与即时吊销。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import PermissionDeniedError
from finrag_saturn.core.security.audit import AuditAction
from finrag_saturn.core.security.password_policy import validate_password
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.types import User

PASSWORD = "Str0ng-Passw0rd!"


class FakeChat:
    def chat(self, messages, *, stream: bool = False):
        return "ok"


def _seed_user(container, username: str, role: str, *, password: str = PASSWORD) -> User:
    user = User(id=username, username=username, role=role)
    container.store.save_user(user)
    container.store.set_password(user.id, hash_password(password))
    return user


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
    _seed_user(container, "sec1", "secadmin")
    _seed_user(container, "sys1", "sysadmin")
    _seed_user(container, "aud1", "auditor")
    app = create_app()
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        yield client, container
    container.store.close()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login(
    client: TestClient,
    username: str,
    password: str = PASSWORD,
    *,
    client_type: str = "admin",
):
    return client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password, "client": client_type},
    )


def _token(
    client: TestClient,
    username: str,
    password: str = PASSWORD,
    *,
    client_type: str = "admin",
) -> str:
    response = _login(client, username, password, client_type=client_type)
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _events(container, action: str):
    return container.store.query(action=action, limit=200)


def test_only_secadmin_can_manage_users(api) -> None:
    client, _ = api
    assert client.get(
        "/api/v1/users", headers={"X-FinRAG-User": "sec1"}
    ).status_code == 401

    for username in ("sys1", "aud1"):
        token = _token(client, username)
        assert client.get("/api/v1/users", headers=_auth(token)).status_code == 403

    token = _token(client, "sec1")
    response = client.get("/api/v1/users", headers=_auth(token))
    assert response.status_code == 200
    assert {item["username"] for item in response.json()} == {
        "admin",  # dev 引导账号（sysadmin）
        "sec1",
        "sys1",
        "aud1",
    }


def test_create_user_with_temporary_password(api) -> None:
    client, container = api
    token = _token(client, "sec1")
    response = client.post(
        "/api/v1/users",
        json={"username": "new1", "dept": "风控部", "role": "analyst"},
        headers={**_auth(token), "User-Agent": "pytest-admin"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["username"] == "new1"
    assert body["user"]["dept"] == "风控部"
    assert body["user"]["role"] == "analyst"
    assert body["user"]["must_change_password"] is True
    temporary = body["temporary_password"]
    assert validate_password(temporary, "new1") == []

    login = _login(client, "new1", temporary, client_type="qa")
    assert login.status_code == 200
    assert login.json()["must_change_password"] is True

    duplicate = client.post(
        "/api/v1/users",
        json={"username": "new1", "role": "sysadmin"},
        headers=_auth(token),
    )
    assert duplicate.status_code == 409

    invalid_role = client.post(
        "/api/v1/users",
        json={"username": "new2", "role": "root"},
        headers=_auth(token),
    )
    assert invalid_role.status_code == 400

    event = _events(container, AuditAction.USER_CREATE)[0]
    assert event.detail["username"] == "new1"
    assert event.detail["user_agent"] == "pytest-admin"
    assert "ip" in event.detail


def test_update_protections_and_disable_revokes_sessions(api) -> None:
    client, container = api
    victim = _seed_user(container, "victim", "analyst")
    victim_token = _token(client, "victim", client_type="qa")
    sec_token = _token(client, "sec1")

    self_update = client.patch(
        "/api/v1/users/sec1",
        json={"dept": "新部门"},
        headers=_auth(sec_token),
    )
    assert self_update.status_code == 403

    missing = client.patch(
        "/api/v1/users/missing", json={"dept": "x"}, headers=_auth(sec_token)
    )
    assert missing.status_code == 404

    updated = client.patch(
        f"/api/v1/users/{victim.id}",
        json={"dept": "合规部", "role": "guest", "disabled": True},
        headers=_auth(sec_token),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["dept"] == "合规部"
    assert updated.json()["role"] == "guest"
    assert updated.json()["disabled"] is True
    assert client.get("/api/v1/auth/me", headers=_auth(victim_token)).status_code == 401

    event = _events(container, AuditAction.USER_UPDATE)[0]
    assert event.detail["changes"] == {
        "dept": "合规部",
        "role": "guest",
        "disabled": True,
    }
    assert event.user_id == "sec1"

    enabled = client.patch(
        f"/api/v1/users/{victim.id}",
        json={"disabled": False},
        headers=_auth(sec_token),
    )
    assert enabled.status_code == 200 and enabled.json()["disabled"] is False


def test_secadmin_cannot_create_privileged_roles(api) -> None:
    """secadmin 不得自建 auditor/secadmin/sysadmin：否则可登录后越权读审计/语料。"""
    client, container = api
    token = _token(client, "sec1")
    for role in ("auditor", "secadmin", "sysadmin"):
        response = client.post(
            "/api/v1/users",
            json={"username": f"new-{role}", "role": role},
            headers=_auth(token),
        )
        assert response.status_code == 403, role
        assert container.store.get_user_by_username(f"new-{role}") is None


def test_secadmin_cannot_modify_or_reset_privileged_accounts(api) -> None:
    client, container = api
    token = _token(client, "sec1")
    for username, role in (
        ("aud1", "auditor"),
        ("sec2", "secadmin"),
        ("sys1", "sysadmin"),
    ):
        target = _seed_user(container, username, role)
        patch = client.patch(
            f"/api/v1/users/{target.id}",
            json={"dept": "x"},
            headers=_auth(token),
        )
        assert patch.status_code == 403, username
        reset = client.post(
            f"/api/v1/users/{target.id}/reset-password", headers=_auth(token)
        )
        assert reset.status_code == 403, username
        assert container.store.get_user_by_id(target.id).role == role


def test_secadmin_cannot_unlock_privileged_account(api) -> None:
    client, container = api
    token = _token(client, "sec1")
    sys1 = container.store.get_user_by_username("sys1")
    future = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    container.store.update_user_security(
        sys1.id, failed_attempts=5, locked_until=future
    )
    response = client.post(
        f"/api/v1/users/{sys1.id}/unlock", headers=_auth(token)
    )
    assert response.status_code == 403
    security = container.store.get_user_security(sys1.id)
    assert security["locked_until"] is not None


def test_last_enabled_sysadmin_protected(api) -> None:
    """CLI 可信通道也不得禁用/降级最后一个启用 sysadmin。"""
    _, container = api
    # dev 引导的 admin 也是 sysadmin；先降级，确保 sys1 是唯一启用 sysadmin。
    admin = container.store.get_user_by_username("admin")
    admin.role = "guest"
    container.store.save_user(admin)
    sys1 = container.store.get_user_by_username("sys1")
    cli_actor = User(id="cli", username="cli", role="secadmin")
    with pytest.raises(PermissionDeniedError, match="最后一个"):
        container.users.update_user(
            sys1.id, actor=cli_actor, disabled=True, allow_sysadmin=True
        )
    with pytest.raises(PermissionDeniedError, match="最后一个"):
        container.users.update_user(
            sys1.id, actor=cli_actor, role="secadmin", allow_sysadmin=True
        )


def test_reset_password_revokes_and_clears_lock(api) -> None:
    client, container = api
    victim = _seed_user(container, "victim", "analyst")
    victim_token = _token(client, "victim", client_type="qa")
    future = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    container.store.update_user_security(
        victim.id, failed_attempts=5, locked_until=future
    )
    sec_token = _token(client, "sec1")

    response = client.post(
        f"/api/v1/users/{victim.id}/reset-password", headers=_auth(sec_token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["must_change_password"] is True
    assert body["user"]["locked"] is False
    assert body["user"]["locked_until"] is None
    temporary = body["temporary_password"]
    assert validate_password(temporary, "victim") == []

    assert client.get("/api/v1/auth/me", headers=_auth(victim_token)).status_code == 401
    assert _login(client, "victim").status_code == 401
    relogin = _login(client, "victim", temporary, client_type="qa")
    assert relogin.status_code == 200 and relogin.json()["must_change_password"] is True
    assert _events(container, AuditAction.PASSWORD_RESET)

    self_reset = client.post(
        "/api/v1/users/sec1/reset-password", headers=_auth(sec_token)
    )
    assert self_reset.status_code == 403


def test_secadmin_cannot_escalate_to_sysadmin(api) -> None:
    client, container = api
    sec_token = _token(client, "sec1")
    created = client.post(
        "/api/v1/users",
        json={"username": "sys2", "role": "sysadmin"},
        headers=_auth(sec_token),
    )
    assert created.status_code == 403
    denied = _events(container, AuditAction.USER_CREATE)
    assert denied and denied[0].outcome == "denied"
    assert denied[0].detail["reason"] == "create_sysadmin_denied"

    sys1_id = _user_id(container, "sys1")
    reset = client.post(
        f"/api/v1/users/{sys1_id}/reset-password", headers=_auth(sec_token)
    )
    assert reset.status_code == 403

    audit_id = _user_id(container, "aud1")
    promote = client.patch(
        f"/api/v1/users/{audit_id}",
        json={"role": "sysadmin"},
        headers=_auth(sec_token),
    )
    assert promote.status_code == 403
    assert container.store.get_user_by_id(audit_id).role == "auditor"


def test_unlock_user(api) -> None:
    client, container = api
    victim = _seed_user(container, "victim", "analyst")
    future = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    container.store.update_user_security(
        victim.id, failed_attempts=5, locked_until=future
    )
    sec_token = _token(client, "sec1")

    response = client.post(
        f"/api/v1/users/{victim.id}/unlock", headers=_auth(sec_token)
    )
    assert response.status_code == 200
    assert response.json()["locked"] is False
    security = container.store.get_user_security(victim.id)
    assert security["failed_attempts"] == 0 and security["locked_until"] is None
    assert _login(client, "victim", client_type="qa").status_code == 200
    assert _events(container, AuditAction.ACCOUNT_UNLOCK)[0].detail["username"] == "victim"


def test_last_enabled_secadmin_protection(tmp_path) -> None:
    settings = Settings(
        db_path=str(tmp_path / "solo.db"),
        data_dir=str(tmp_path / "data"),
        env="dev",
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
        storage_backend="local",
    )
    container = build_container(settings, chat=FakeChat(), embedder=None)
    try:
        only = _seed_user(container, "only", "secadmin")
        actor = User(id="cli", username="cli", role="secadmin")
        with pytest.raises(PermissionDeniedError):
            container.users.update_user(
                only.id, actor=actor, disabled=True, allow_sysadmin=True
            )
        with pytest.raises(PermissionDeniedError):
            container.users.update_user(
                only.id, actor=actor, role="auditor", allow_sysadmin=True
            )

        _seed_user(container, "other", "secadmin")
        profile = container.users.update_user(
            only.id, actor=actor, role="auditor", allow_sysadmin=True
        )
        assert profile.user.role == "auditor"
        # 现在 other 是唯一启用的安全管理员，禁用同样被拒绝。
        with pytest.raises(PermissionDeniedError):
            container.users.update_user(
                _user_id(container, "other"),
                actor=actor,
                disabled=True,
                allow_sysadmin=True,
            )
    finally:
        container.store.close()


def _user_id(container, username: str) -> str:
    user = container.store.get_user_by_username(username)
    assert user is not None
    return user.id
