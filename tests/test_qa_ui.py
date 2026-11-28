"""问答端登录门禁纯逻辑单测：登录/首登改密状态迁移与 _require_login 分流。

不启动 Streamlit 运行时：qa_app 末尾的 ``__main__`` guard 允许安全 import，
本文件用最小 ``st`` 桩直接驱动真实回调，API 调用全部经假 ``api_request``，
零网络、零生产接触。断言覆盖：登录成功建立身份（client=qa）；须改密时受限
token 只驻留 pending 并由门禁内改密完成；改密成功/失效清 pending；本地校验
不发请求；失败按 API 文案展示；空输入不发请求；门禁/放行分流。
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
        self.tokens: list[str | None] = []
        self.json_bodies: list[dict[str, Any] | None] = []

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
        self.tokens.append(token)
        self.json_bodies.append(kwargs.get("json"))
        if self.responses:
            return self.responses.pop(0)
        return 200, {"ok": True}


@pytest.fixture()
def ui(monkeypatch: pytest.MonkeyPatch) -> tuple[_FakeSt, _FakeApi, Settings]:
    st = _FakeSt()
    api = _FakeApi()
    settings = Settings(env="dev", storage_backend="local")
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
    # 登录请求声明问答端身份（放行 analyst/guest），口令只进请求体。
    assert api.json_bodies[0] == {
        "username": "alice",
        "password": "S3cret-Pw!",
        "client": "qa",
    }
    assert "S3cret-Pw!" not in repr(st.session_state)
    assert "_qa_access_cookie" not in st.session_state
    assert "_token_ok" not in st.session_state


def test_must_change_password_enters_gate_change_form(ui) -> None:
    st, api, settings = ui
    api.responses.append((200, dict(LOGIN_OK_PAYLOAD, must_change_password=True)))

    qa_app._submit_login(settings, "alice", "S3cret-Pw!")

    assert "qa_auth" not in st.session_state
    # 受限改密 token 只驻留 pending 状态，用于门禁内完成改密。
    assert st.session_state["_qa_pending_change"] == {
        "token": "tok-1",
        "username": "alice",
    }
    assert "_qa_login_notice" not in st.session_state
    assert "_qa_login_error" not in st.session_state
    assert st.rerun_calls == 1
    # 未拉取会话列表（未进入问答界面）。
    assert api.calls == [("POST", "/api/v1/auth/login")]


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


def test_change_password_success_returns_to_login(ui) -> None:
    st, api, settings = ui
    st.session_state["_qa_pending_change"] = {
        "token": "tok-change",
        "username": "alice",
    }
    api.responses.append((200, {"ok": True}))

    qa_app._submit_change_password(
        settings, "Old-Passw0rd!", "N3w-Str0ng-Passw0rd!", "N3w-Str0ng-Passw0rd!"
    )

    assert "_qa_pending_change" not in st.session_state
    assert st.session_state["_qa_login_notice"] == "密码已更新，请使用新密码重新登录。"
    assert st.rerun_calls == 1
    assert api.calls == [("POST", "/api/v1/auth/change-password")]
    assert api.tokens == ["tok-change"]
    assert api.json_bodies[0] == {
        "old_password": "Old-Passw0rd!",
        "new_password": "N3w-Str0ng-Passw0rd!",
    }
    assert "Old-Passw0rd!" not in repr(st.session_state)
    assert "N3w-Str0ng-Passw0rd!" not in repr(st.session_state)


def test_change_password_local_validation_skips_api(ui) -> None:
    st, api, settings = ui
    st.session_state["_qa_pending_change"] = {
        "token": "tok-change",
        "username": "alice",
    }

    qa_app._submit_change_password(settings, "", "N3w-Str0ng-Passw0rd!", "N3w-Str0ng-Passw0rd!")
    assert st.session_state["_qa_change_error"] == "请完整填写当前密码与新密码。"

    qa_app._submit_change_password(settings, "Old-Passw0rd!", "N3w-1", "N3w-2")
    assert st.session_state["_qa_change_error"] == "两次输入的新密码不一致。"
    assert api.calls == []
    assert st.rerun_calls == 0


def test_change_password_wrong_old_keeps_pending_and_shows_error(ui) -> None:
    """原密码错误是 400 校验错误，不得按 401 会话失效处理。"""
    st, api, settings = ui
    st.session_state["_qa_pending_change"] = {
        "token": "tok-change",
        "username": "alice",
    }
    api.responses.append(
        (400, {"code": "ValidationError", "message": "原密码不正确", "detail": ""})
    )

    qa_app._submit_change_password(
        settings, "Wr0ng-Passw0rd!", "N3w-Str0ng-Passw0rd!", "N3w-Str0ng-Passw0rd!"
    )

    assert st.session_state["_qa_pending_change"]["token"] == "tok-change"
    assert st.session_state["_qa_change_error"] == "原密码不正确"
    assert st.rerun_calls == 0


def test_refresh_sessions_clears_messages_when_current_missing(ui) -> None:
    st, api, settings = ui
    st.session_state.update(
        {
            "sessions": [{"id": "s2"}],
            "session_id": "gone",
            "messages": [{"role": "user", "content": "旧对话"}],
        }
    )
    api.responses.append((200, [{"id": "s2"}]))

    qa_app._refresh_sessions(settings, "tok")

    assert st.session_state["session_id"] is None
    assert st.session_state["messages"] == []


def test_switch_to_temp_session_clears_previous_messages(ui, monkeypatch) -> None:
    st, _, settings = ui
    st.session_state.update(
        {
            "sessions": [{"id": "s1", "title": "已保存"}],
            "session_id": "s1",
            "messages": [{"role": "user", "content": "旧对话"}],
        }
    )
    monkeypatch.setattr(
        st,
        "selectbox",
        lambda *args, **kwargs: qa_app._TEMP_SESSION_LABEL,
        raising=False,
    )

    qa_app._session_picker(settings, "tok")

    assert st.session_state["session_id"] is None
    assert st.session_state["messages"] == []


def test_change_password_expired_session_clears_pending(ui) -> None:
    st, api, settings = ui
    st.session_state["_qa_pending_change"] = {
        "token": "tok-change",
        "username": "alice",
    }
    api.responses.append((401, {"message": "会话已失效"}))

    qa_app._submit_change_password(
        settings, "Old-Passw0rd!", "N3w-Str0ng-Passw0rd!", "N3w-Str0ng-Passw0rd!"
    )

    assert "_qa_pending_change" not in st.session_state
    assert st.session_state["_qa_login_notice"] == "会话已失效，请重新登录。"
    assert st.rerun_calls == 1


# ---------------------------------------------------------------------------
# 刷新保持登录：SID 会话句柄（服务端 token，浏览器只有不透明句柄）
# ---------------------------------------------------------------------------
def _patch_cookies(
    monkeypatch: pytest.MonkeyPatch, sid: str
) -> tuple[list[str], list[tuple[str, str]]]:
    """固定 read_cookie 返回值，并记录 delete/set 调用。"""
    deletes: list[str] = []
    sets: list[tuple[str, str]] = []
    monkeypatch.setattr(qa_app.browser_state, "read_cookie", lambda name: sid)
    monkeypatch.setattr(
        qa_app.browser_state, "delete_cookie", lambda name: deletes.append(name)
    )
    monkeypatch.setattr(
        qa_app.browser_state,
        "set_cookie",
        lambda name, value, **kwargs: sets.append((name, value)),
    )
    return deletes, sets


def test_login_success_persists_sid_and_flushes_cookie(ui, monkeypatch) -> None:
    st, api, settings = ui
    qa_app._SESSION_VAULT.clear()
    _deletes, sets = _patch_cookies(monkeypatch, "")
    api.responses.extend([(200, LOGIN_OK_PAYLOAD), (200, [])])

    qa_app._submit_login(settings, "alice", "S3cret-Pw!")

    sid = str(st.session_state.get("qa_sid") or "")
    assert sid
    assert qa_app._SESSION_VAULT.resolve(sid) == "tok-1"
    # 写 Cookie 的脚本排队到下一轮渲染（回调里 rerun 会丢弃本轮元素）。
    assert st.session_state.get("_qa_cookie_op") == ("set", sid)

    qa_app._flush_cookie_op()
    assert sets == [("fs_qa_sid", sid)]
    assert "_qa_cookie_op" not in st.session_state
    qa_app._SESSION_VAULT.clear()


def test_must_change_login_does_not_persist_sid(ui) -> None:
    st, api, settings = ui
    qa_app._SESSION_VAULT.clear()
    api.responses.append((200, dict(LOGIN_OK_PAYLOAD, must_change_password=True)))


    qa_app._submit_login(settings, "alice", "S3cret-Pw!")

    assert "qa_sid" not in st.session_state
    assert qa_app._SESSION_VAULT.active_count() == 0
    assert st.session_state.get("_qa_cookie_op") == ("delete", "")


def test_restore_after_refresh_uses_sid(ui, monkeypatch) -> None:
    st, api, settings = ui
    qa_app._SESSION_VAULT.clear()
    sid = qa_app._SESSION_VAULT.issue("tok-1")
    deletes, _sets = _patch_cookies(monkeypatch, sid)
    gate_calls: list[Settings] = []
    monkeypatch.setattr(qa_app, "_render_login_gate", gate_calls.append)
    api.responses.extend(
        [
            (200, {"username": "alice", "role": "analyst"}),
            (200, [{"id": "s1"}]),
        ]
    )

    assert qa_app._require_login(settings) is True

    assert gate_calls == []
    assert st.session_state["qa_auth"] == {
        "token": "tok-1",
        "username": "alice",
        "role": "analyst",
    }
    assert st.session_state.get("qa_sid") == sid
    assert st.session_state.sessions == [{"id": "s1"}]
    assert api.calls == [
        ("GET", "/api/v1/auth/me"),
        ("GET", "/api/v1/qa/sessions"),
    ]
    assert api.tokens == ["tok-1", "tok-1"]
    assert deletes == []
    qa_app._SESSION_VAULT.clear()


def test_restore_unknown_sid_clears_cookie_and_gates(ui, monkeypatch) -> None:
    st, api, settings = ui
    qa_app._SESSION_VAULT.clear()
    deletes, _sets = _patch_cookies(monkeypatch, "no-such-sid")
    gate_calls: list[Settings] = []
    monkeypatch.setattr(qa_app, "_render_login_gate", gate_calls.append)

    assert qa_app._require_login(settings) is False

    assert gate_calls == [settings]
    assert deletes == ["fs_qa_sid"]
    assert api.calls == []
    assert "qa_auth" not in st.session_state


@pytest.mark.parametrize(
    "me_response",
    [
        (200, {"username": "admin", "role": "sysadmin"}),
        (401, {"message": "会话已失效"}),
    ],
    ids=["role-mismatch", "api-401"],
)
def test_restore_rejects_mismatch_and_revokes(ui, monkeypatch, me_response) -> None:
    st, api, settings = ui
    qa_app._SESSION_VAULT.clear()
    sid = qa_app._SESSION_VAULT.issue("tok-1")
    deletes, _sets = _patch_cookies(monkeypatch, sid)
    gate_calls: list[Settings] = []
    monkeypatch.setattr(qa_app, "_render_login_gate", gate_calls.append)
    api.responses.append(me_response)

    assert qa_app._require_login(settings) is False

    assert gate_calls == [settings]
    assert deletes == ["fs_qa_sid"]
    assert qa_app._SESSION_VAULT.resolve(sid) is None
    assert "qa_auth" not in st.session_state


def test_restore_api_unreachable_keeps_sid_and_gates(ui, monkeypatch) -> None:
    st, api, settings = ui
    qa_app._SESSION_VAULT.clear()
    sid = qa_app._SESSION_VAULT.issue("tok-1")
    deletes, _sets = _patch_cookies(monkeypatch, sid)
    gate_calls: list[Settings] = []
    monkeypatch.setattr(qa_app, "_render_login_gate", gate_calls.append)
    api.responses.append((0, "无法连接 API 服务"))

    assert qa_app._require_login(settings) is False

    # 网络失败不吊销句柄：API 恢复后刷新仍可恢复登录。
    assert gate_calls == [settings]
    assert deletes == []
    assert qa_app._SESSION_VAULT.resolve(sid) == "tok-1"
    qa_app._SESSION_VAULT.clear()


def test_logout_revokes_sid_and_queues_cookie_delete(ui) -> None:
    st, api, settings = ui
    qa_app._SESSION_VAULT.clear()
    sid = qa_app._SESSION_VAULT.issue("tok-1")
    st.session_state["qa_auth"] = {
        "token": "tok-1",
        "username": "alice",
        "role": "analyst",
    }
    st.session_state["qa_sid"] = sid
    api.responses.append((200, {"ok": True}))

    qa_app._handle_logout(settings)

    assert qa_app._SESSION_VAULT.resolve(sid) is None
    assert "qa_sid" not in st.session_state
    assert "qa_auth" not in st.session_state
    assert st.session_state.get("_qa_cookie_op") == ("delete", "")
    assert api.calls == [("POST", "/api/v1/auth/logout")]
