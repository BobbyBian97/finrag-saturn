"""管理端 UI TOTP 敏感状态清理路径（R4 复测 P2）。

不启动 Streamlit 运行时：admin_app 末尾的 ``__main__`` guard 允许安全
import，本文件用最小 ``st`` 桩直接驱动真实回调（_submit_login /
_submit_totp_login / _set_page / _handle_logout / _api），断言：

- ``admin_totp_pending``（二步登录暂存口令，保留设计见源码注释）只在
  二次输入窗口内存活：成功 / 非 TOTP 失败 / 退出登录即清除；
- ``admin_totp_material``（绑定 secret/otpauth）在 verify/disable 成功、
  切换页面、退出登录、会话 401 失效时清除，绝不跨页面驻留。

全部 API 调用经假 ``api_request``，零网络、零生产接触。
"""
from __future__ import annotations

from typing import Any

import pytest

import finrag_saturn.ui.admin_app as admin_app
from finrag_saturn.config import Settings

LOGIN_OK_PAYLOAD: dict[str, Any] = {
    "token": "tok-1",
    "expires_at": "2026-11-20T12:00:00+00:00",
    "must_change_password": False,
    "user": {
        "id": "admin",
        "username": "admin",
        "dept": "",
        "role": "sysadmin",
        "disabled": False,
        "must_change_password": False,
        "locked": False,
    },
}


class _SessionState(dict):
    """dict 桩：兼容 st.session_state 的属性与下标两种访问。"""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:  # pragma: no cover - 桩行为
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


class _FakeSt:
    def __init__(self) -> None:
        self.session_state = _SessionState()
        self.query_params: dict[str, str] = {}
        self.rerun_calls = 0

    def rerun(self) -> None:
        self.rerun_calls += 1


class _FakeApi:
    """脚本化响应队列；未提供响应时兜底 (200, {"ok": True})。"""

    def __init__(self, responses: list[tuple[int, Any]] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[tuple[str, str]] = []

    def __call__(
        self,
        settings: Settings,
        method: str,
        path: str,
        *,
        user: str | None = None,
        token: str | None = None,
        **kwargs: Any,
    ) -> tuple[int, Any]:
        self.calls.append((method, path))
        if self.responses:
            return self.responses.pop(0)
        return 200, {"ok": True}


# 登录/绑定敏感键：清零断言的目标（admin_gate_notice/admin_flash 等纯
# 展示文本可保留，不属于敏感面）。
_SENSITIVE_KEYS = (
    "admin_token",
    "admin_identity",
    "admin_expires",
    "admin_totp_pending",
    "admin_totp_material",
)


def _assert_sensitive_cleared(st: _FakeSt) -> None:
    for key in _SENSITIVE_KEYS:
        assert key not in st.session_state, f"敏感状态未清除：{key}"


@pytest.fixture()
def ui(monkeypatch: pytest.MonkeyPatch) -> tuple[_FakeSt, _FakeApi, Settings]:
    st = _FakeSt()
    api = _FakeApi()
    settings = Settings(env="test", storage_backend="local")
    monkeypatch.setattr(admin_app, "st", st)
    monkeypatch.setattr(admin_app, "api_request", api)
    return st, api, settings


def _fill_credentials(st: _FakeSt, username: str, password: str) -> None:
    st.session_state["fs-login-username-0"] = username
    st.session_state["fs-login-password-0"] = password


def _fill_totp_code(st: _FakeSt, code: str) -> None:
    st.session_state["fs-login-totp-0"] = code


def test_totp_pending_password_lifecycle(ui) -> None:
    """二步登录暂存口令：仅存活于二次输入窗口（保留设计的清理路径验证）。"""
    st, api, settings = ui
    _fill_credentials(st, "admin", "S3cret-Pw!")

    # 第一步：口令通过但缺动态码 → totp_required → 暂存口令。
    api.responses.append((401, {"code": "totp_required", "message": "需要动态码"}))
    admin_app._submit_login(settings)
    pending = st.session_state.get("admin_totp_pending")
    assert pending == {"username": "admin", "password": "S3cret-Pw!"}

    # 第二步：动态码错 → 保留暂存以便重试（每次重试受服务端锁定阈值约束）。
    _fill_totp_code(st, "000000")
    api.responses.append((401, {"code": "invalid_totp", "message": "动态口令错误"}))
    admin_app._submit_totp_login(settings)
    assert st.session_state.get("admin_totp_pending") == pending
    assert st.session_state.get("admin_gate_error")

    # 重试成功 → 暂存清除，会话写入。
    _fill_totp_code(st, "123456")
    api.responses.append((200, LOGIN_OK_PAYLOAD))
    admin_app._submit_totp_login(settings)
    assert "admin_totp_pending" not in st.session_state
    assert st.session_state.get("admin_token") == "tok-1"
    assert "S3cret-Pw!" not in repr(st.session_state)


def test_totp_pending_cleared_on_non_totp_failure_and_logout(ui) -> None:
    st, api, settings = ui
    _fill_credentials(st, "admin", "S3cret-Pw!")
    api.responses.append((401, {"code": "totp_required", "message": "需要动态码"}))
    admin_app._submit_login(settings)
    assert st.session_state.get("admin_totp_pending")

    # 非 TOTP 类失败（口令变更/锁定）→ 退回账号密码表单并清除暂存。
    _fill_totp_code(st, "123456")
    api.responses.append((401, {"code": "AuthenticationError", "message": "账号已锁定"}))
    admin_app._submit_totp_login(settings)
    assert "admin_totp_pending" not in st.session_state
    assert st.session_state.get("admin_gate_error")

    # 「返回账号密码登录」：暂存口令与表单 widget 值（含口令框）一并清除。
    api.responses.append((401, {"code": "totp_required", "message": "需要动态码"}))
    admin_app._submit_login(settings)
    assert st.session_state.get("admin_totp_pending")
    admin_app._abandon_totp_second_step(0)
    _assert_sensitive_cleared(st)
    assert "S3cret-Pw!" not in repr(st.session_state)
    assert not [k for k in st.session_state if str(k).startswith("fs-login-")]
    assert st.session_state.get("_gate_form_nonce") == 1

    # 重新进入二次输入后退出登录：敏感状态（含暂存口令）全部清除。
    st.session_state["_gate_form_nonce"] = 0
    _fill_credentials(st, "admin", "S3cret-Pw!")
    api.responses.append((401, {"code": "totp_required", "message": "需要动态码"}))
    admin_app._submit_login(settings)
    assert st.session_state.get("admin_totp_pending")
    st.session_state["admin_token"] = "tok-1"
    admin_app._handle_logout(settings)
    _assert_sensitive_cleared(st)
    assert "S3cret-Pw!" not in repr(st.session_state)
    assert not [k for k in st.session_state if str(k).startswith("fs-login-")]
    assert st.rerun_calls == 1


def test_totp_material_cleared_on_page_switch_and_stays_on_totp(ui) -> None:
    st, _api, settings = ui
    st.session_state["admin_totp_material"] = {
        "secret": "KRSXG5CTMZXQ",
        "otpauth_url": "otpauth://totp/FinRAG-Saturn:admin?secret=KRSXG5CTMZXQ",
    }

    # 留在本页（重复点击本页导航）不清除：enroll→verify 流程依赖它跨轮存活。
    admin_app._set_page("totp")
    assert st.session_state.get("admin_totp_material")
    assert st.query_params.get("page") == "totp"

    # 切到其他页面：立即清除，绝不跨页面驻留。
    admin_app._set_page("documents")
    assert "admin_totp_material" not in st.session_state
    assert st.session_state.get("admin_page") == "documents"


def test_totp_material_cleared_on_logout_and_session_invalidation(ui) -> None:
    st, api, settings = ui
    st.session_state["admin_token"] = "tok-1"
    st.session_state["admin_totp_material"] = {"secret": "KRSXG5CTMZXQ", "otpauth_url": "x"}
    st.session_state["admin_totp_pending"] = {"username": "admin", "password": "pw"}

    # 会话失效（任一管理 API 返回 401）：敏感状态清空并 rerun 回登录页。
    api.responses.append((401, {"code": "AuthenticationError", "message": "会话失效"}))
    status, _payload = admin_app._api(settings, "GET", "/api/v1/auth/totp/status")
    assert status == 401
    assert api.calls == [("GET", "/api/v1/auth/totp/status")]
    _assert_sensitive_cleared(st)
    assert st.rerun_calls == 1

    # 退出登录路径同样清空。
    st.session_state["admin_token"] = "tok-2"
    st.session_state["admin_totp_material"] = {"secret": "S", "otpauth_url": "y"}
    admin_app._handle_logout(settings)
    assert "admin_totp_material" not in st.session_state
    assert "admin_token" not in st.session_state


# ---------------------------------------------------------------------------
# 刷新保持登录：SID 会话句柄（服务端 token，浏览器只有不透明句柄）
# ---------------------------------------------------------------------------
def _patch_cookies(
    monkeypatch: pytest.MonkeyPatch, sid: str
) -> tuple[list[str], list[tuple[str, str]]]:
    """固定 read_cookie 返回值，并记录 delete/set 调用。"""
    deletes: list[str] = []
    sets: list[tuple[str, str]] = []
    monkeypatch.setattr(admin_app.browser_state, "read_cookie", lambda name: sid)
    monkeypatch.setattr(
        admin_app.browser_state, "delete_cookie", lambda name: deletes.append(name)
    )
    monkeypatch.setattr(
        admin_app.browser_state,
        "set_cookie",
        lambda name, value, **kwargs: sets.append((name, value)),
    )
    return deletes, sets


def test_login_success_persists_sid_and_flushes_cookie(ui, monkeypatch) -> None:
    st, api, settings = ui
    admin_app._SESSION_VAULT.clear()
    _deletes, sets = _patch_cookies(monkeypatch, "")
    _fill_credentials(st, "admin", "S3cret-Pw!")
    api.responses.append((200, LOGIN_OK_PAYLOAD))

    admin_app._submit_login(settings)

    sid = str(st.session_state.get("admin_sid") or "")
    assert sid
    assert admin_app._SESSION_VAULT.resolve(sid) == "tok-1"
    assert st.session_state.get("_admin_sid_cookie_op") == ("set", sid)

    admin_app._flush_admin_cookie_op()
    assert sets == [("fs_admin_sid", sid)]
    assert "_admin_sid_cookie_op" not in st.session_state
    admin_app._SESSION_VAULT.clear()


def test_must_change_login_does_not_persist_sid(ui) -> None:
    st, api, settings = ui
    admin_app._SESSION_VAULT.clear()
    _fill_credentials(st, "admin", "S3cret-Pw!")
    api.responses.append(
        (200, dict(LOGIN_OK_PAYLOAD, must_change_password=True))
    )

    admin_app._submit_login(settings)

    assert st.session_state.get("admin_must_change") is True
    assert "admin_sid" not in st.session_state
    assert admin_app._SESSION_VAULT.active_count() == 0
    assert st.session_state.get("_admin_sid_cookie_op") == ("delete", "")


def test_restore_after_refresh_uses_sid(ui, monkeypatch) -> None:
    st, api, settings = ui
    admin_app._SESSION_VAULT.clear()
    sid = admin_app._SESSION_VAULT.issue("tok-1")
    deletes, _sets = _patch_cookies(monkeypatch, sid)
    gate_calls: list[Settings] = []
    monkeypatch.setattr(admin_app, "_render_login_page", gate_calls.append)
    identity = dict(LOGIN_OK_PAYLOAD["user"])
    api.responses.extend([(200, identity), (200, identity)])

    assert admin_app._require_login(settings) is True

    assert gate_calls == []
    assert st.session_state.get("admin_token") == "tok-1"
    assert st.session_state.get("admin_sid") == sid
    assert st.session_state.get("admin_identity") == identity
    assert api.calls == [
        ("GET", "/api/v1/auth/me"),
        ("GET", "/api/v1/auth/me"),
    ]
    assert deletes == []
    admin_app._SESSION_VAULT.clear()


def test_restore_rejects_role_mismatch_and_revokes(ui, monkeypatch) -> None:
    st, api, settings = ui
    admin_app._SESSION_VAULT.clear()
    sid = admin_app._SESSION_VAULT.issue("tok-qa")
    deletes, _sets = _patch_cookies(monkeypatch, sid)
    gate_calls: list[Settings] = []
    monkeypatch.setattr(admin_app, "_render_login_page", gate_calls.append)
    api.responses.append((200, {"username": "alice", "role": "analyst"}))

    assert admin_app._require_login(settings) is False

    assert gate_calls == [settings]
    assert deletes == ["fs_admin_sid"]
    assert admin_app._SESSION_VAULT.resolve(sid) is None
    assert "admin_token" not in st.session_state


def test_restore_api_unreachable_keeps_sid_and_gates(ui, monkeypatch) -> None:
    st, api, settings = ui
    admin_app._SESSION_VAULT.clear()
    sid = admin_app._SESSION_VAULT.issue("tok-1")
    deletes, _sets = _patch_cookies(monkeypatch, sid)
    gate_calls: list[Settings] = []
    monkeypatch.setattr(admin_app, "_render_login_page", gate_calls.append)
    api.responses.append((0, "无法连接 API 服务"))

    assert admin_app._require_login(settings) is False

    # 网络失败不吊销句柄：API 恢复后刷新仍可恢复登录。
    assert gate_calls == [settings]
    assert deletes == []
    assert admin_app._SESSION_VAULT.resolve(sid) == "tok-1"
    admin_app._SESSION_VAULT.clear()


def test_api_401_revokes_sid(ui) -> None:
    st, api, settings = ui
    admin_app._SESSION_VAULT.clear()
    sid = admin_app._SESSION_VAULT.issue("tok-1")
    st.session_state["admin_token"] = "tok-1"
    st.session_state["admin_sid"] = sid
    api.responses.append((401, {"message": "会话失效"}))

    admin_app._api(settings, "GET", "/api/v1/documents")

    assert admin_app._SESSION_VAULT.resolve(sid) is None
    assert "admin_sid" not in st.session_state
    assert st.session_state.get("_admin_sid_cookie_op") == ("delete", "")
    assert st.rerun_calls == 1
