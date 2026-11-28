"""TOTP API（T3）：enroll/verify/disable/status + 登录三分支 + 开关边界。

沿用 test_auth_api 的 TestClient + tmp_path SQLite 模式，绝不连接生产。
动态码用真实时钟即时计算（±1 步容忍覆盖跨步抖动）。
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.security.audit import AuditAction
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.core.totp import step_for, totp_at
from finrag_saturn.services.auth_service import LOGIN_ERROR_MESSAGE
from finrag_saturn.types import User

PASSWORD = "Str0ng-Passw0rd!"


class FakeChat:
    def chat(self, messages, *, stream: bool = False):
        return "ok"


def _seed_user(container, username: str, role: str) -> User:
    user = User(id=username, username=username, role=role)
    container.store.save_user(user)
    container.store.set_password(user.id, hash_password(PASSWORD))
    return user


def _make_api(tmp_path, *, totp_enable: bool = True):
    settings = Settings(
        db_path=str(tmp_path / "finrag.db"),
        data_dir=str(tmp_path / "data"),
        env="dev",
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
        storage_backend="local",
        totp_enable=totp_enable,
    )
    container = build_container(settings, chat=FakeChat(), embedder=None)
    _seed_user(container, "admin", "sysadmin")
    _seed_user(container, "sec1", "secadmin")
    _seed_user(container, "aud1", "auditor")
    app = create_app(settings=settings)
    app.dependency_overrides[get_container] = lambda: container
    return TestClient(app), container


@pytest.fixture()
def api(tmp_path):
    client, container = _make_api(tmp_path)
    with client:
        yield client, container
    container.store.close()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login(
    client: TestClient,
    username: str,
    *,
    password: str = PASSWORD,
    totp_code: str | None = None,
):
    body = {"username": username, "password": password}
    if totp_code is not None:
        body["totp_code"] = totp_code
    return client.post("/api/v1/auth/login", json=body)


def _token(client: TestClient, username: str) -> str:
    response = _login(client, username)
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _live_code(secret: str, drift: int = 0) -> str:
    return totp_at(secret, step_for(time.time()) + drift)


def _events(container, action: str):
    return container.store.query(action=action, limit=100)


def test_totp_full_flow_with_login_branches(api) -> None:
    client, container = api
    token = _token(client, "admin")

    # 初始状态：未绑定。
    status = client.get("/api/v1/auth/totp/status", headers=_auth(token))
    assert status.status_code == 200
    assert status.json() == {
        "enabled": False,
        "pending": False,
        "confirmed_at": None,
        "issuer": "FinRAG-Saturn",
    }

    # enroll：下发 secret + otpauth；此时 enabled=false（pending）。
    enroll = client.post("/api/v1/auth/totp/enroll", headers=_auth(token))
    assert enroll.status_code == 200, enroll.text
    material = enroll.json()
    assert set(material) == {"secret", "otpauth_url"}
    secret = material["secret"]
    assert material["otpauth_url"].startswith("otpauth://totp/FinRAG-Saturn:admin?")
    assert f"secret={secret}" in material["otpauth_url"]
    status = client.get("/api/v1/auth/totp/status", headers=_auth(token))
    assert status.json()["pending"] is True and status.json()["enabled"] is False

    # 未启用可重复 enroll（覆盖旧密钥）。
    re_enroll = client.post("/api/v1/auth/totp/enroll", headers=_auth(token))
    assert re_enroll.status_code == 200
    assert re_enroll.json()["secret"] != secret
    secret = re_enroll.json()["secret"]

    # verify：错码 401；对码启用。
    wrong = f"{(int(_live_code(secret)) + 1) % 10**6:06d}"
    verify = client.post(
        "/api/v1/auth/totp/verify", json={"code": wrong}, headers=_auth(token)
    )
    assert verify.status_code == 401
    verify = client.post(
        "/api/v1/auth/totp/verify",
        json={"code": _live_code(secret)},
        headers=_auth(token),
    )
    assert verify.status_code == 200, verify.text
    status = client.get("/api/v1/auth/totp/status", headers=_auth(token))
    body = status.json()
    assert body["enabled"] is True and body["confirmed_at"]

    # 已启用：再次 enroll 需先 disable。
    assert (
        client.post("/api/v1/auth/totp/enroll", headers=_auth(token)).status_code
        == 409
    )

    # 登录三分支：缺码 totp_required；错码 invalid_totp；对码成功发 token。
    missing = _login(client, "admin")
    assert missing.status_code == 401
    assert missing.json() == {
        "code": "totp_required",
        "message": missing.json()["message"],
        "detail": "",
    }
    assert missing.json()["message"]
    # 缺码响应不下发会话 Cookie。
    assert "finrag_session" not in missing.cookies

    bad = _login(client, "admin", totp_code=f"{(int(_live_code(secret)) + 1) % 10**6:06d}")
    assert bad.status_code == 401
    assert bad.json()["code"] == "invalid_totp"

    good_code = _live_code(secret, drift=1)
    good = _login(client, "admin", totp_code=good_code)
    assert good.status_code == 200, good.text
    assert good.json()["token"]

    # 重放：同一物理码不可再次使用（无论窗口如何漂移）。
    replay = _login(client, "admin", totp_code=good_code)
    assert replay.status_code == 401
    assert replay.json()["code"] == "invalid_totp"

    # disable：错码 401；对码清空 secret。
    disable_wrong = client.post(
        "/api/v1/auth/totp/disable",
        json={"code": f"{(int(_live_code(secret)) + 1) % 10**6:06d}"},
        headers=_auth(token),
    )
    assert disable_wrong.status_code == 401
    # 白盒复位重放锚点，模拟跨步后的新码窗口（避免测试内等待 30s）。
    container.store._execute("UPDATE users SET totp_last_step = 0 WHERE id = 'admin'")
    disable = client.post(
        "/api/v1/auth/totp/disable",
        json={"code": _live_code(secret)},
        headers=_auth(token),
    )
    assert disable.status_code == 200, disable.text
    status = client.get("/api/v1/auth/totp/status", headers=_auth(token))
    assert status.json() == {
        "enabled": False,
        "pending": False,
        "confirmed_at": None,
        "issuer": "FinRAG-Saturn",
    }
    # 禁用后登录回到单因素现状。
    assert _login(client, "admin").status_code == 200

    # 审计：enroll/enable/disable 与 TOTP 登录失败均留痕，且不含 secret。
    for action in (
        AuditAction.TOTP_ENROLL,
        AuditAction.TOTP_ENABLE,
        AuditAction.TOTP_DISABLE,
    ):
        events = _events(container, action)
        assert events, action
        assert secret not in repr([event.detail for event in events])
    failures = _events(container, AuditAction.LOGIN_FAILED)
    reasons = {event.detail.get("reason") for event in failures}
    assert "bad_totp" in reasons and "totp_replay" in reasons


def test_totp_wrong_password_keeps_uniform_login_error(api) -> None:
    client, container = api
    token = _token(client, "admin")
    enroll = client.post("/api/v1/auth/totp/enroll", headers=_auth(token))
    secret = enroll.json()["secret"]
    verified = client.post(
        "/api/v1/auth/totp/verify",
        json={"code": _live_code(secret)},
        headers=_auth(token),
    )
    assert verified.status_code == 200

    # 口令错误优先于 TOTP：统一 401 文案，不泄露 TOTP 状态；未知用户同理。
    for username in ("admin", "no-such-user"):
        response = _login(
            client, username, password="Wr0ng-Passw0rd!", totp_code="123456"
        )
        assert response.status_code == 401
        assert response.json()["code"] == "AuthenticationError"
        assert response.json()["message"] == LOGIN_ERROR_MESSAGE


def test_totp_role_gate_auditor_forbidden(api) -> None:
    client, _ = api
    token = _token(client, "aud1")
    for method, path, kwargs in (
        ("get", "/api/v1/auth/totp/status", {}),
        ("post", "/api/v1/auth/totp/enroll", {}),
        ("post", "/api/v1/auth/totp/verify", {"json": {"code": "123456"}}),
        ("post", "/api/v1/auth/totp/disable", {"json": {"code": "123456"}}),
    ):
        response = getattr(client, method)(path, headers=_auth(token), **kwargs)
        assert response.status_code == 403, (method, path, response.text)
        assert response.json()["code"] == "PermissionDeniedError"
    # secadmin 属于允许角色。
    sec_token = _token(client, "sec1")
    enroll = client.post("/api/v1/auth/totp/enroll", headers=_auth(sec_token))
    assert enroll.status_code == 200


def test_totp_endpoints_404_and_login_unchanged_when_disabled(tmp_path) -> None:
    client, container = _make_api(tmp_path, totp_enable=False)
    with client:
        token = _token(client, "admin")
        for method, path, kwargs in (
            ("get", "/api/v1/auth/totp/status", {}),
            ("post", "/api/v1/auth/totp/enroll", {}),
            ("post", "/api/v1/auth/totp/verify", {"json": {"code": "123456"}}),
            ("post", "/api/v1/auth/totp/disable", {"json": {"code": "123456"}}),
        ):
            response = getattr(client, method)(path, headers=_auth(token), **kwargs)
            assert response.status_code == 404, (method, path)
            assert response.json()["code"] == "NotFoundError"

        # 库内存在已启用的绑定（模拟灰度前存量）：开关关闭登录与现状一致。
        container.store.set_user_totp_secret("admin", "KRSXG5CTMZTQ====")
        container.store.confirm_user_totp(
            "admin", confirmed_at="2026-11-20T00:00:00+00:00", last_step=0
        )
        response = _login(client, "admin")  # 不带 totp_code，仍直接成功
        assert response.status_code == 200, response.text
        # 多余的 totp_code 字段也不影响关闭态行为。
        assert _login(client, "admin", totp_code="123456").status_code == 200
    container.store.close()


def test_totp_endpoints_require_full_session(api) -> None:
    """password_change 会话（强制改密）不允许管理 TOTP。"""
    client, container = api
    from finrag_saturn.core.security.passwords import hash_password as _hash

    user = User(id="first", username="first", role="sysadmin")
    container.store.save_user(user)
    container.store.set_password(
        user.id, _hash(PASSWORD), must_change_password=True
    )
    response = _login(client, "first")
    assert response.status_code == 200
    assert response.json()["must_change_password"] is True
    token = response.json()["token"]
    assert (
        client.get("/api/v1/auth/totp/status", headers=_auth(token)).status_code == 403
    )
    assert (
        client.post("/api/v1/auth/totp/enroll", headers=_auth(token)).status_code == 403
    )


def test_totp_lockout_after_repeated_bad_codes(api) -> None:
    client, container = api
    token = _token(client, "admin")
    secret = client.post("/api/v1/auth/totp/enroll", headers=_auth(token)).json()[
        "secret"
    ]
    verified = client.post(
        "/api/v1/auth/totp/verify",
        json={"code": _live_code(secret)},
        headers=_auth(token),
    )
    assert verified.status_code == 200

    wrong = f"{(int(_live_code(secret)) + 1) % 10**6:06d}"
    for _ in range(5):
        response = _login(client, "admin", totp_code=wrong)
        assert response.status_code == 401
        assert response.json()["code"] == "invalid_totp"
    # 锁定后按既有锁定语义统一 401（不再暴露 TOTP 语义）。
    locked = _login(client, "admin", totp_code=_live_code(secret, drift=1))
    assert locked.status_code == 401
    assert locked.json()["code"] == "AuthenticationError"
    assert locked.json()["message"] == LOGIN_ERROR_MESSAGE
    assert _events(container, AuditAction.ACCOUNT_LOCKED)


# ---------------------------------------------------------------------------
# R4 复测修复（P1）：Unicode 数字码统一 401（曾裸 500）；verify/disable
# 失败计入既有锁定阈值（曾可持会话盲试 6 位码）。
# ---------------------------------------------------------------------------
_SUPERSCRIPT = {
    0: 0x2070, 1: 0x00B9, 2: 0x00B2, 3: 0x00B3,
    4: 0x2074, 5: 0x2075, 6: 0x2076, 7: 0x2077, 8: 0x2078, 9: 0x2079,
}


def _shift_digits(code: str, base: int) -> str:
    return "".join(chr(base + int(d)) for d in code)


def _unicode_variants(real: str) -> list[str]:
    """「正确码」的 Unicode-Nd/No 同形写法 + ASCII 混排 + 超长。"""
    return [
        _shift_digits(real, 0xFF10),  # 全角 １２３４５６
        _shift_digits(real, 0x0660),  # 阿拉伯-印度 ١٢٣٤٥٦
        _shift_digits(real, 0x0966),  # 天城文
        _shift_digits(real, 0x2080),  # 下标
        "".join(chr(_SUPERSCRIPT[int(d)]) for d in real),  # 上标
        real[0] + _shift_digits(real, 0xFF10)[1:],  # ASCII/全角混排
    ]


def test_totp_verify_keeps_operating_session_not_newest(api) -> None:
    """绑定 MFA 应保留当前操作会话，而不是按 rowid 保留最新登录。"""
    client, _ = api
    operating = _token(client, "admin")  # 先登录（旧）
    newer = _token(client, "admin")  # 后登录（新）
    secret = client.post(
        "/api/v1/auth/totp/enroll", headers=_auth(operating)
    ).json()["secret"]
    assert client.post(
        "/api/v1/auth/totp/verify",
        json={"code": _live_code(secret)},
        headers=_auth(operating),
    ).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_auth(operating)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_auth(newer)).status_code == 401


def test_cli_reset_totp_clears_binding_and_sessions(api) -> None:
    """验证器丢失时的运维通道：CLI 清除绑定并吊销全部会话。"""
    client, container = api
    token = _token(client, "admin")
    secret = client.post(
        "/api/v1/auth/totp/enroll", headers=_auth(token)
    ).json()["secret"]
    assert client.post(
        "/api/v1/auth/totp/verify",
        json={"code": _live_code(secret)},
        headers=_auth(token),
    ).status_code == 200
    assert container.store.get_user_totp("admin")["totp_enabled"] is True

    container.users.reset_totp(
        "admin", actor=User(id="cli", username="cli", role="secadmin")
    )
    totp = container.store.get_user_totp("admin")
    assert totp["totp_enabled"] is False and totp["totp_secret"] is None
    assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 401


def test_totp_verify_revokes_older_sessions(api) -> None:
    """MFA 绑定完成即吊销其它旧会话：被盗会话不能继续有效。"""
    client, _ = api
    older = _token(client, "admin")
    current = _token(client, "admin")
    secret = client.post(
        "/api/v1/auth/totp/enroll", headers=_auth(current)
    ).json()["secret"]
    verified = client.post(
        "/api/v1/auth/totp/verify",
        json={"code": _live_code(secret)},
        headers=_auth(current),
    )
    assert verified.status_code == 200
    assert client.get("/api/v1/auth/me", headers=_auth(older)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_auth(current)).status_code == 200


def test_totp_api_unicode_codes_always_401_never_500(api) -> None:
    """全角/Unicode-Nd 数字、上标、混排、超长输入：三个入口均 401 无 500。

    TestClient 默认对未捕获异常直接抛出测试错误——每个断言走到即证明
    修复前 hmac.compare_digest 的 TypeError 已消除。三个分支用独立账号，
    各自的失败计数互不干扰（阈值 5）。
    """
    client, container = api

    # -- 分支 1：/totp/verify（绑定 pending 态）--
    sec_token = _token(client, "sec1")
    secret = client.post("/api/v1/auth/totp/enroll", headers=_auth(sec_token)).json()[
        "secret"
    ]
    real = _live_code(secret)
    for code in _unicode_variants(real)[:4]:  # 4 次 < 阈值 5，不触发锁定
        response = client.post(
            "/api/v1/auth/totp/verify", json={"code": code}, headers=_auth(sec_token)
        )
        assert response.status_code == 401, (code[:20], response.text)
        assert response.json()["code"] == "TotpInvalidError"
    security = container.store.get_user_security("sec1")
    assert security["failed_attempts"] == 4
    assert security["locked_until"] is None  # 偶发输错不锁死
    # 对码（emoji 等非数字符号按分组符剥离）→ 200 且失败计数清零。
    emoji = client.post(
        "/api/v1/auth/totp/verify",
        json={"code": "\U0001F600" + _live_code(secret)},
        headers=_auth(sec_token),
    )
    assert emoji.status_code == 200, emoji.text
    assert container.store.get_user_security("sec1")["failed_attempts"] == 0
    # 超长（20 万全角字符 ≈600KB，低于 1MiB 请求体门）同样不抛异常：按无效码 401。
    overlong = client.post(
        "/api/v1/auth/totp/verify",
        json={"code": "１" * 200_000},
        headers=_auth(sec_token),
    )
    assert overlong.status_code == 401
    assert overlong.json()["code"] == "TotpInvalidError"
    assert container.store.get_user_security("sec1")["failed_attempts"] == 1

    # -- 分支 2：/auth/login（已启用 TOTP 的账号）--
    admin_token = _token(client, "admin")
    admin_secret = client.post(
        "/api/v1/auth/totp/enroll", headers=_auth(admin_token)
    ).json()["secret"]
    enabled = client.post(
        "/api/v1/auth/totp/verify",
        json={"code": _live_code(admin_secret)},
        headers=_auth(admin_token),
    )
    assert enabled.status_code == 200
    admin_real = _live_code(admin_secret)
    # 4 次（3 个 Unicode 同形 + 1 个 ASCII 超长）< 阈值 5，不触发锁定。
    for code in _unicode_variants(admin_real)[:3] + ["1" * 10**6]:
        response = _login(client, "admin", totp_code=code)
        assert response.status_code == 401, (code[:20], response.text)
        assert response.json()["code"] == "invalid_totp"
    security = container.store.get_user_security("admin")
    assert security["failed_attempts"] == 4
    assert security["locked_until"] is None

    # -- 分支 3：/totp/disable（绑定 pending 态；独立 secadmin 账号）--
    _seed_user(container, "sec2", "secadmin")
    sec2_token = _token(client, "sec2")
    sec2_secret = client.post(
        "/api/v1/auth/totp/enroll", headers=_auth(sec2_token)
    ).json()["secret"]
    sec2_real = _live_code(sec2_secret)
    for code in _unicode_variants(sec2_real)[:2]:
        response = client.post(
            "/api/v1/auth/totp/disable", json={"code": code}, headers=_auth(sec2_token)
        )
        assert response.status_code == 401, (code[:20], response.text)
        assert response.json()["code"] == "TotpInvalidError"
    assert container.store.get_user_security("sec2")["failed_attempts"] == 2
    # 对码禁用成功 → 计数清零 + 解绑。
    disabled = client.post(
        "/api/v1/auth/totp/disable",
        json={"code": _live_code(sec2_secret)},
        headers=_auth(sec2_token),
    )
    assert disabled.status_code == 200, disabled.text
    assert container.store.get_user_security("sec2")["failed_attempts"] == 0
    status = client.get("/api/v1/auth/totp/status", headers=_auth(sec2_token))
    assert status.json()["pending"] is False and status.json()["enabled"] is False


def test_totp_verify_bruteforce_locks_and_revokes_session(api) -> None:
    """持会话对 /totp/verify 连发错码：达阈值锁定、吊销会话、审计留痕。"""
    client, container = api
    token = _token(client, "admin")
    secret = client.post("/api/v1/auth/totp/enroll", headers=_auth(token)).json()[
        "secret"
    ]
    for _ in range(5):
        wrong = f"{(int(_live_code(secret)) + 1) % 10**6:06d}"
        response = client.post(
            "/api/v1/auth/totp/verify", json={"code": wrong}, headers=_auth(token)
        )
        assert response.status_code == 401, response.text
        assert response.json()["code"] == "TotpInvalidError"
    # 第 5 次即锁定：审计 + 吊销全部会话。
    assert container.store.get_user_security("admin")["locked_until"] is not None
    assert _events(container, AuditAction.ACCOUNT_LOCKED)
    # 会话已吊销：同 token 再调用一律 401（与 test_auth_api 锁定语义一致）。
    revoked = client.post(
        "/api/v1/auth/totp/verify",
        json={"code": f"{(int(_live_code(secret)) + 1) % 10**6:06d}"},
        headers=_auth(token),
    )
    assert revoked.status_code == 401
    # 登录同样被锁定兜底拦截（统一 401 文案）。
    locked_login = _login(client, "admin")
    assert locked_login.status_code == 401
    assert locked_login.json()["code"] == "AuthenticationError"
    assert locked_login.json()["message"] == LOGIN_ERROR_MESSAGE


def test_totp_disable_bruteforce_locks_and_revokes_session(api) -> None:
    """持会话对 /totp/disable 连发错码：同样计入锁定阈值。"""
    client, container = api
    _seed_user(container, "sec9", "secadmin")
    token = _token(client, "sec9")
    secret = client.post("/api/v1/auth/totp/enroll", headers=_auth(token)).json()[
        "secret"
    ]
    for _ in range(5):
        wrong = f"{(int(_live_code(secret)) + 1) % 10**6:06d}"
        response = client.post(
            "/api/v1/auth/totp/disable", json={"code": wrong}, headers=_auth(token)
        )
        assert response.status_code == 401, response.text
        assert response.json()["code"] == "TotpInvalidError"
    assert container.store.get_user_security("sec9")["locked_until"] is not None
    assert _events(container, AuditAction.ACCOUNT_LOCKED)
    # 会话已吊销：同 token 再调用一律 401。
    revoked = client.post(
        "/api/v1/auth/totp/disable",
        json={"code": f"{(int(_live_code(secret)) + 1) % 10**6:06d}"},
        headers=_auth(token),
    )
    assert revoked.status_code == 401
