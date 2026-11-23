"""问答端登录门禁纯逻辑单测：_submit_login 状态迁移与 _require_login 分流。

不启动 Streamlit 运行时：qa_app 末尾的 ``__main__`` guard 允许安全 import，
本文件用最小 ``st`` 桩直接驱动真实回调，API 调用全部经假 ``api_request``，
零网络、零生产接触。断言覆盖：登录成功建立身份；须改密不进入问答且 token
不落 state；失败按 API 文案展示并清理旧提示；空输入不发请求；门禁/放行分流。
"""
from __future__ import annotations

from typing import Any

import pytest

import finrag_saturn.ui.qa_app as qa_app
from finrag_saturn.config import Settings

LOGIN_OK_PAYLOAD: dict[str, Any] = {
    "token": "tok-1",
    "expires_at": "2026-11-23T12:00:00+00:00",
    "must_change_password": False,
    "user": {"username": "alice", "role": "analyst"},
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
        token: str | None = None,
        **kwargs: Any,
    ) -> tuple[int, Any]:
        self.calls.append((method, path))
        if self.responses:
            return self.responses.pop(0)
        return 200, {"ok": True}


@pytest.fixture()
def ui(monkeypatch: pytest.MonkeyPatch) -> tuple[_FakeSt, _FakeApi, Settings]:
    st = _FakeSt()
    api = _FakeApi()
    settings = Settings(env="test", storage_backend="local")
    monkeypatch.setattr(qa_app, "st", st)
    monkeypatch.setattr(qa_app, "api_request", api)
    return st, api, settings


def test_login_success_establishes_identity(ui) -> None:
    st, api, settings = ui
    api.responses.extend([(200, LOGIN_OK_PAYLOAD), (200, [{"id": "s1"}])])

    qa_app._submit_login(settings, " alice ", "S3cret-Pw!")

    assert st.session_state.get("qa_auth") == {
        "token": "tok-1",
        "username": "alice",
        "role": "analyst",
    }
    assert st.session_state.sessions == [{"id": "s1"}]
    assert st.rerun_calls == 1
    assert api.calls == [
        ("POST", "/api/v1/auth/login"),
        ("GET", "/api/v1/qa/sessions"),
    ]
    # 口令只进请求体，绝不落 session_state；旧门禁的 Cookie 状态不再出现。
    assert "S3cret-Pw!" not in repr(st.session_state)
    assert "_qa_access_cookie" not in st.session_state
    assert "_token_ok" not in st.session_state


def test_must_change_password_blocks_entry(ui) -> None:
    st, api, settings = ui
    api.responses.append((200, dict(LOGIN_OK_PAYLOAD, must_change_password=True)))

    qa_app._submit_login(settings, "alice", "S3cret-Pw!")

    assert "qa_auth" not in st.session_state
    assert "管理端" in str(st.session_state.get("_qa_login_notice"))
    assert "_qa_login_error" not in st.session_state
    assert st.rerun_calls == 0
    # 须改密的 token 不落 state，也不触发会话拉取。
    assert api.calls == [("POST", "/api/v1/auth/login")]
    assert "tok-1" not in repr(st.session_state)


def test_login_failures_use_api_message_and_clear_notice(ui) -> None:
    st, api, settings = ui

    st.session_state["_qa_login_notice"] = "旧提示"
    api.responses.append((401, {"message": "用户名或口令错误"}))
    qa_app._submit_login(settings, "alice", "wrong")
    assert st.session_state.get("_qa_login_error") == "用户名或口令错误"
    assert "_qa_login_notice" not in st.session_state
    assert "qa_auth" not in st.session_state

    api.responses.append((423, {"message": "账号已锁定，请稍后重试"}))
    qa_app._submit_login(settings, "alice", "wrong")
    assert st.session_state.get("_qa_login_error") == "账号已锁定，请稍后重试"

    api.responses.append((403, {"message": "该角色不允许登录问答端"}))
    qa_app._submit_login(settings, "alice", "wrong")
    assert st.session_state.get("_qa_login_error") == "该角色不允许登录问答端"
    assert len(api.calls) == 3


def test_empty_credentials_do_not_call_api(ui) -> None:
    st, api, settings = ui

    qa_app._submit_login(settings, "  ", "S3cret-Pw!")
    assert st.session_state.get("_qa_login_error") == "请输入用户名和密码。"
    qa_app._submit_login(settings, "alice", "")
    assert st.session_state.get("_qa_login_error") == "请输入用户名和密码。"
    assert api.calls == []
    assert st.rerun_calls == 0


def test_require_login_gates_until_authenticated(ui, monkeypatch) -> None:
    st, _api, settings = ui
    gate_calls: list[Settings] = []
    monkeypatch.setattr(qa_app, "_render_login_gate", gate_calls.append)

    assert qa_app._require_login(settings) is False
    assert gate_calls == [settings]

    st.session_state["qa_auth"] = {
        "token": "tok-1",
        "username": "alice",
        "role": "analyst",
    }
    assert qa_app._require_login(settings) is True
    assert gate_calls == [settings]
