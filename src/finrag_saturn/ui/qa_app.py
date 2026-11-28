"""问答端入口（Streamlit）：系统账号登录门禁 + 会话管理 + 引用溯源 + 拒答提示。

所有数据仍经 REST API 获取；本文件只负责呈现层。
最外层门禁即系统账号登录：经 POST /api/v1/auth/login 校验用户名/密码，
成功后即进入问答界面。登录 token 只驻留服务端（``st.session_state`` 与
进程内 ``SessionVault``）；浏览器仅保存不透明 SID（会话 Cookie），刷新后
凭 SID 恢复登录态并经 API 复核，绝不把 token 写进浏览器。
未登录不进入问答界面；进入后侧栏只展示身份区与会话管理，不提供匿名通道。
启动：
    python -m streamlit run src/finrag_saturn/ui/qa_app.py
"""
from __future__ import annotations

import html

import streamlit as st

from finrag_saturn.config import Settings, load_app_settings
from finrag_saturn.services.auth_service import QA_LOGIN_ROLES
from finrag_saturn.types import Citation
from finrag_saturn.ui import browser_state, theme
from finrag_saturn.ui.api_client import api_error_message, api_request
from finrag_saturn.ui.components import brand
from finrag_saturn.ui.components.citations import render_citations
from finrag_saturn.ui.session_vault import default_vault, ttl_seconds_from_settings
from finrag_saturn.ui.stream_client import stream_ask

_TEMP_SESSION_LABEL = "（临时对话 · 不保存）"
_ASSISTANT_AVATAR = brand.app_icon_data_uri() or brand.mark_data_uri() or "🪐"

# 刷新保持登录：浏览器只存不透明 SID（会话 Cookie），token 留服务端句柄表。
# 句柄表单例必须取自被导入的库模块：Streamlit 每轮 rerun 都会重执行本入口
# 脚本，脚本内直接构造的 SessionVault 每轮都是空表（刷新必回登录页）。
_SESSION_COOKIE = "fs_qa_sid"
_SESSION_VAULT = default_vault()

_REASON_LABELS = {
    "no_evidence": "未检索到可用依据",
    "low_score": "检索相关度低于阈值",
    "generator_no_basis": "生成端未找到可引用依据",
}

_ROLE_LABELS = {
    "sysadmin": "系统管理员",
    "secadmin": "安全管理员",
    "auditor": "安全审计员",
    "analyst": "分析师",
    "guest": "游客",
}

_SUGGESTIONS = (
    "比较近三年营业收入与毛利率的变化",
    "该公司的主要风险因素有哪些？",
    "监管对关联交易披露有哪些要求？",
    "总结最新研报的核心结论",
)

# 加载反馈统一放在交互框上，不使用 Streamlit 右上角的运行状态。
_QA_CSS = """
[data-testid="stStatusWidget"] { display: none !important; }
"""

_BUSY_CSS = """
/* 生成中：进度贴到交互框上 */
[data-testid="stBottomBlockContainer"] { position: relative; }

[data-testid="stBottomBlockContainer"]::before {
  content: "正在检索证据 → 生成回答";
  position: absolute;
  left: 50%;
  bottom: calc(100% + 2px);
  transform: translateX(-50%);
  z-index: 3;
  padding: 3px 11px;
  border: 1px solid light-dark(rgba(138, 97, 31, 0.3), rgba(227, 179, 83, 0.3));
  border-radius: var(--fs-radius-pill);
  background: light-dark(rgba(255, 253, 247, 0.95), rgba(11, 18, 32, 0.92));
  color: var(--fs-gold-bright);
  font-size: 0.7rem;
  font-weight: 500;
  letter-spacing: 0.08em;
  white-space: nowrap;
  box-shadow: 0 10px 28px -18px light-dark(rgba(138, 97, 31, 0.35), rgba(227, 179, 83, 0.85));
  animation: fs-busy-breathe 1.6s ease-in-out infinite;
  pointer-events: none;
}

[data-testid="stChatInput"] {
  position: relative;
  border-color: light-dark(rgba(138, 97, 31, 0.55), rgba(227, 179, 83, 0.5)) !important;
  box-shadow: 0 0 0 1px light-dark(rgba(138, 97, 31, 0.18), rgba(227, 179, 83, 0.16)),
    0 18px 44px -30px light-dark(rgba(138, 97, 31, 0.28), rgba(227, 179, 83, 0.75));
}

[data-testid="stChatInput"]::after {
  content: "";
  position: absolute;
  left: 1px;
  right: 1px;
  bottom: 1px;
  height: 2px;
  border-radius: 0 0 var(--fs-radius-card) var(--fs-radius-card);
  background: linear-gradient(
    90deg,
    light-dark(rgba(138, 97, 31, 0), rgba(227, 179, 83, 0)) 0%,
    light-dark(rgba(138, 97, 31, 0.85), rgba(227, 179, 83, 0.85)) 35%,
    light-dark(rgba(111, 75, 16, 0.95), rgba(244, 214, 140, 0.95)) 50%,
    light-dark(rgba(138, 97, 31, 0.85), rgba(227, 179, 83, 0.85)) 65%,
    light-dark(rgba(138, 97, 31, 0), rgba(227, 179, 83, 0)) 100%
  );
  background-size: 45% 100%;
  background-repeat: no-repeat;
  animation: fs-busy-scan 1.35s linear infinite;
  pointer-events: none;
}

[data-testid="stChatInput"],
[data-testid="stChatInput"] * { cursor: progress; }

[data-testid="stChatInput"] textarea {
  color: var(--fs-gold-bright);
  -webkit-text-fill-color: var(--fs-gold-bright);
  opacity: 1;
}

[data-testid="stChatInput"] textarea::placeholder {
  color: light-dark(rgba(111, 75, 16, 0.72), rgba(244, 214, 140, 0.72));
  -webkit-text-fill-color: light-dark(rgba(111, 75, 16, 0.72), rgba(244, 214, 140, 0.72));
}

@keyframes fs-busy-scan {
  0% { background-position: -60% 0; }
  100% { background-position: 160% 0; }
}

@keyframes fs-busy-breathe {
  0%, 100% { border-color: light-dark(rgba(138, 97, 31, 0.22), rgba(227, 179, 83, 0.22)); }
  50% { border-color: light-dark(rgba(138, 97, 31, 0.55), rgba(227, 179, 83, 0.55)); }
}

@media (max-width: 900px) {
  [data-testid="stBottomBlockContainer"]::before {
    font-size: 0.64rem;
    padding: 2px 8px;
  }
}

@media (prefers-reduced-motion: reduce) {
  [data-testid="stBottomBlockContainer"]::before,
  [data-testid="stChatInput"]::after { animation: none; }
}
"""


# 多轮问答后主区需要滚动查看；新消息落定后自动定位到最新内容。
_SCROLL_BOTTOM_SCRIPT = """
<script>
(() => {
  const jump = () => {
    const box =
      document.querySelector('[data-testid="stAppScrollToBottomContainer"]') ||
      document.querySelector('[data-testid="stMain"]');
    if (box) box.scrollTop = box.scrollHeight;
  };
  jump();
  requestAnimationFrame(jump);
  setTimeout(jump, 150);
  setTimeout(jump, 450);
})();
</script>
"""


def _inject_qa_css() -> None:
    st.markdown(f"<style>{_QA_CSS}</style>", unsafe_allow_html=True)


def _inject_busy_css() -> None:
    st.markdown(f"<style>{_BUSY_CSS}</style>", unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# 登录门禁
# ---------------------------------------------------------------------------
def _render_login_gate(settings: Settings) -> None:
    """品牌化系统账号登录门禁：登录成功即进入问答，未登录不展示问答界面。"""
    pending = st.session_state.get("_qa_pending_change")
    if isinstance(pending, dict) and pending.get("token"):
        _render_change_password_gate(settings, pending)
        return
    _left, center, _right = st.columns([1, 1.15, 1])
    with center:
        with st.container(key="fs-gate"):
            st.markdown(
                '<div class="fs-gate">'
                f'{brand.mark_img(css_class="fs-gate__mark", alt="FinRAG Saturn 品牌符号")}'
                '<div class="fs-gate__eyebrow">PRIVATE FINANCIAL KNOWLEDGE ENGINE</div>'
                '<h1 class="fs-gate__title">FinRAG '
                '<span class="fs-gate__accent">Saturn</span></h1>'
                '<p class="fs-gate__text">金融级可信问答 · 引用可溯源 · 私有化部署。'
                "<br/>请使用系统账号登录。</p>"
                "</div>",
                unsafe_allow_html=True,
                anchors=False,
            )
            with st.form("fs_login_form", border=False):
                username = st.text_input(
                    "用户名",
                    placeholder="用户名",
                    label_visibility="collapsed",
                    key="fs-gate-username",
                )
                password = st.text_input(
                    "密码",
                    type="password",
                    placeholder="密码",
                    label_visibility="collapsed",
                    key="fs-gate-password",
                )
                submitted = st.form_submit_button(
                    "登录并进入", type="primary", width="stretch"
                )
            if submitted:
                _submit_login(settings, username, password)
            error = st.session_state.pop("_qa_login_error", None)
            if error:
                st.markdown(
                    f'<div class="fs-gate__error" role="alert">'
                    f"{html.escape(str(error))}</div>",
                    unsafe_allow_html=True,
                )
            notice = st.session_state.get("_qa_login_notice")
            if notice:
                st.warning(str(notice))
            st.markdown(
                '<div class="fs-gate__hint">本系统面向内部授权用户 · '
                "请在可信网络中访问</div>",
                unsafe_allow_html=True,
            )


def _submit_change_password(
    settings: Settings, old_password: str, new_password: str, confirm: str
) -> None:
    """首登改密回调：本地校验后调用 API；成功后清 pending 回登录表单。"""
    pending = st.session_state.get("_qa_pending_change")
    token = str(pending.get("token") or "") if isinstance(pending, dict) else ""
    if not token:
        st.session_state["_qa_login_notice"] = "会话已失效，请重新登录。"
        st.rerun()
        return
    if not old_password or not new_password or not confirm:
        st.session_state["_qa_change_error"] = "请完整填写当前密码与新密码。"
        return
    if new_password != confirm:
        st.session_state["_qa_change_error"] = "两次输入的新密码不一致。"
        return
    status, payload = api_request(
        settings,
        "POST",
        "/api/v1/auth/change-password",
        token=token,
        json={"old_password": old_password, "new_password": new_password},
    )
    if status in (200, 401):
        st.session_state.pop("_qa_pending_change", None)
        st.session_state.pop("_qa_change_error", None)
        st.session_state["_qa_login_notice"] = (
            "密码已更新，请使用新密码重新登录。"
            if status == 200
            else "会话已失效，请重新登录。"
        )
        st.rerun()
        return
    st.session_state["_qa_change_error"] = (
        api_error_message(payload) or "修改密码失败，请稍后重试。"
    )


def _render_change_password_gate(settings: Settings, pending: dict) -> None:
    """首登改密：与登录门同款品牌容器，改密成功后回登录表单。"""
    username = str(pending.get("username") or "—")
    _left, center, _right = st.columns([1, 1.15, 1])
    with center:
        with st.container(key="fs-gate"):
            st.markdown(
                '<div class="fs-gate">'
                f'{brand.mark_img(css_class="fs-gate__mark", alt="FinRAG Saturn 品牌符号")}'
                '<div class="fs-gate__eyebrow">SECURITY · PASSWORD ROTATION</div>'
                '<h1 class="fs-gate__title">请设置<span class="fs-gate__accent">新密码</span></h1>'
                f'<p class="fs-gate__text">账号 {html.escape(username)} 首次登录或口令已被重置，'
                "请先设置新密码再进入问答。</p>"
                "</div>",
                unsafe_allow_html=True,
                anchors=False,
            )
            with st.form("fs_qa_change_form", border=False):
                old_password = st.text_input(
                    "当前密码",
                    type="password",
                    placeholder="当前密码",
                    label_visibility="collapsed",
                    key="fs-qa-change-old",
                )
                new_password = st.text_input(
                    "新密码",
                    type="password",
                    placeholder="新密码",
                    label_visibility="collapsed",
                    key="fs-qa-change-new",
                )
                confirm = st.text_input(
                    "确认新密码",
                    type="password",
                    placeholder="再次输入新密码",
                    label_visibility="collapsed",
                    key="fs-qa-change-confirm",
                )
                submitted = st.form_submit_button(
                    "修改密码并返回登录", type="primary", width="stretch"
                )
            if submitted:
                _submit_change_password(settings, old_password, new_password, confirm)
            error = st.session_state.pop("_qa_change_error", None)
            if error:
                st.markdown(
                    f'<div class="fs-gate__error" role="alert">'
                    f"{html.escape(str(error))}</div>",
                    unsafe_allow_html=True,
                )
            if st.button(
                "取消并退出",
                type="tertiary",
                width="stretch",
                key="fs-qa-change-cancel",
            ):
                st.session_state.pop("_qa_pending_change", None)
                st.session_state.pop("_qa_change_error", None)
                st.session_state["_qa_login_notice"] = "已取消改密，请重新登录。"
                st.rerun()
            st.markdown(
                '<div class="fs-gate__hint">新口令至少 12 位，包含大写、小写、数字、'
                "特殊字符中的至少 3 类；修改后需使用新密码重新登录</div>",
                unsafe_allow_html=True,
            )


def _require_login(settings: Settings) -> bool:
    """未登录时渲染登录门禁并阻断问答界面。"""
    if _auth_token():
        return True
    if _restore_browser_session(settings):
        return True
    _render_login_gate(settings)
    return False


def _queue_scroll_bottom() -> None:
    """排队「渲染后滚动到最新消息」：``st.rerun`` 会丢弃本轮已排队的元素。"""
    st.session_state["_qa_scroll_bottom"] = True


def _flush_scroll_bottom_op() -> None:
    if st.session_state.pop("_qa_scroll_bottom", False):
        browser_state.run_script(_SCROLL_BOTTOM_SCRIPT)


# ---------------------------------------------------------------------------
# 数据与会话状态
# ---------------------------------------------------------------------------
def _to_citations(items: list[dict]) -> list[Citation]:
    return [
        Citation(
            doc_id=item.get("doc_id", ""),
            title=item.get("title", ""),
            page=item.get("page"),
            section=item.get("section"),
            snippet=item.get("snippet", ""),
            chunk_id=item.get("chunk_id", ""),
        )
        for item in items
    ]


def _init_state() -> None:
    st.session_state.setdefault("sessions", [])
    st.session_state.setdefault("session_id", None)
    st.session_state.setdefault("messages", [])


def _auth_state() -> dict:
    """当前登录态：token 仅存服务端（st.session_state），浏览器只有 SID。"""
    auth = st.session_state.get("qa_auth")
    return auth if isinstance(auth, dict) else {}


def _auth_token() -> str | None:
    token = _auth_state().get("token")
    return str(token) if token else None


def _queue_cookie_op(mode: str, sid: str = "") -> None:
    """排队 Cookie 写/清脚本（回调里 rerun 会丢弃本轮元素，渲染需下一轮执行）。"""
    st.session_state["_qa_cookie_op"] = (mode, sid)


def _flush_cookie_op() -> None:
    op = st.session_state.pop("_qa_cookie_op", None)
    if not (isinstance(op, tuple) and len(op) == 2):
        return
    mode, sid = op
    if mode == "set" and sid:
        browser_state.set_cookie(_SESSION_COOKIE, str(sid))
    elif mode == "delete":
        browser_state.delete_cookie(_SESSION_COOKIE)


def _persist_session(settings: Settings, token: str) -> None:
    """登录成功：服务端登记 token，浏览器只写 SID（会话 Cookie）。"""
    sid = _SESSION_VAULT.issue(
        token, ttl_seconds=ttl_seconds_from_settings(settings)
    )
    st.session_state["qa_sid"] = sid
    _queue_cookie_op("set", sid)


def _drop_persisted_session() -> None:
    """退出/失效：吊销服务端句柄并排队清除浏览器 SID Cookie。"""
    sid = str(st.session_state.pop("qa_sid", "") or "")
    if sid:
        _SESSION_VAULT.revoke(sid)
    _queue_cookie_op("delete")


def _restore_browser_session(settings: Settings) -> bool:
    """刷新后按浏览器 SID 恢复登录态；token 只从服务端句柄表取。

    句柄未知/过期、API 复核失败或角色不属于问答端时，吊销并直接清除
    Cookie（本函数运行在正常渲染轮次，可直接下发脚本）。
    """
    sid = browser_state.read_cookie(_SESSION_COOKIE)
    if not sid:
        return False
    token = _SESSION_VAULT.resolve(sid)
    if token is None:
        browser_state.delete_cookie(_SESSION_COOKIE)
        return False
    status, payload = api_request(settings, "GET", "/api/v1/auth/me", token=token)
    if status in (401, 403):
        _SESSION_VAULT.revoke(sid)
        browser_state.delete_cookie(_SESSION_COOKIE)
        return False
    if status != 200 or not isinstance(payload, dict):
        # API 暂不可达/异常响应：不吊销句柄，下次刷新仍可恢复。
        return False
    if str(payload.get("role") or "") not in QA_LOGIN_ROLES:
        _SESSION_VAULT.revoke(sid)
        browser_state.delete_cookie(_SESSION_COOKIE)
        return False
    st.session_state["qa_auth"] = {
        "token": token,
        "username": str(payload.get("username") or ""),
        "role": str(payload.get("role") or ""),
    }
    st.session_state["qa_sid"] = sid
    st.session_state.sessions = []
    st.session_state.session_id = None
    st.session_state.messages = []
    status_sessions, sessions = api_request(
        settings, "GET", "/api/v1/qa/sessions", token=token
    )
    if status_sessions == 200 and isinstance(sessions, list):
        st.session_state.sessions = sessions
    return True


def _handle_logout(settings: Settings) -> None:
    """退出登录：best-effort 吊销服务端会话并清空本地登录态与会话视图。"""
    token = _auth_token()
    if token:
        api_request(settings, "POST", "/api/v1/auth/logout", token=token)
    _drop_persisted_session()
    st.session_state.pop("qa_auth", None)
    st.session_state.sessions = []
    st.session_state.session_id = None
    st.session_state.messages = []
    _sync_session_param(None)
    st.rerun()


def _submit_login(settings: Settings, username: str, password: str) -> None:
    """登录回调（门禁与身份共用）：token 只写入 session_state；错误按 API 返回如实展示。"""
    name = username.strip()
    if not name or not password:
        st.session_state.pop("_qa_login_notice", None)
        st.session_state["_qa_login_error"] = "请输入用户名和密码。"
        return
    status, payload = api_request(
        settings,
        "POST",
        "/api/v1/auth/login",
        json={"username": name, "password": password, "client": "qa"},
    )
    if status == 200 and isinstance(payload, dict) and payload.get("token"):
        if payload.get("must_change_password"):
            # 首登/重置后：改密 token 只存 session_state，门禁内直接完成改密；
            # 改密态不落浏览器 SID（避免刷新跳过改密）。
            _drop_persisted_session()
            st.session_state.pop("_qa_login_error", None)
            st.session_state.pop("_qa_login_notice", None)
            st.session_state["_qa_pending_change"] = {
                "token": str(payload["token"]),
                "username": name,
            }
            st.rerun()
            return
        user_info = payload.get("user") if isinstance(payload.get("user"), dict) else {}
        st.session_state["qa_auth"] = {
            "token": str(payload["token"]),
            "username": str(user_info.get("username") or name),
            "role": str(user_info.get("role") or ""),
        }
        _persist_session(settings, str(payload["token"]))
        st.session_state.pop("_qa_login_error", None)
        st.session_state.pop("_qa_login_notice", None)
        st.session_state.sessions = []
        st.session_state.session_id = None
        st.session_state.messages = []
        _sync_session_param(None)
        status_sessions, sessions = api_request(
            settings, "GET", "/api/v1/qa/sessions", token=_auth_token()
        )
        if status_sessions == 200 and isinstance(sessions, list):
            st.session_state.sessions = sessions
        st.rerun()
        return
    st.session_state.pop("_qa_login_notice", None)
    st.session_state["_qa_login_error"] = (
        api_error_message(payload) or "登录失败，请核对用户名与密码。"
    )


def _restore_from_query(settings: Settings) -> None:
    """刷新后恢复已保存会话（消息重新从 API 拉取；仅登录后可用）。"""
    if st.session_state.get("_qa_query_restored"):
        return
    st.session_state["_qa_query_restored"] = True
    # 旧版自由填写用户名的 URL 身份参数已下线，出现即清理。
    if "user" in st.query_params:
        del st.query_params["user"]
    token = _auth_token()
    session_param = str(st.query_params.get("session") or "").strip()
    if not token or not session_param:
        if not token and session_param:
            _sync_session_param(None)
        return
    status, payload = api_request(
        settings, "GET", "/api/v1/qa/sessions", token=token
    )
    if status != 200 or not isinstance(payload, list):
        st.error(api_error_message(payload))
        return
    st.session_state.sessions = payload
    if not any(str(item.get("id")) == session_param for item in payload):
        _sync_session_param(None)
        return
    st.session_state.session_id = session_param
    msg_status, messages = api_request(
        settings,
        "GET",
        f"/api/v1/qa/sessions/{session_param}/messages",
        token=token,
    )
    if msg_status == 200 and isinstance(messages, list):
        st.session_state.messages = messages
        _queue_scroll_bottom()
    else:
        st.error(api_error_message(messages))


def _sync_session_param(session_id: str | None) -> None:
    """把当前会话写入 URL，刷新时据此恢复对话。"""
    if session_id:
        if str(st.query_params.get("session") or "") != str(session_id):
            st.query_params["session"] = str(session_id)
        return
    if "session" in st.query_params:
        del st.query_params["session"]


def _session_title(session: dict) -> str:
    return str(session.get("title") or "未命名会话")


def _session_label(session: dict) -> str:
    session_id = str(session.get("id", ""))
    return f"{_session_title(session)} · {session_id[:8]}"


def _refresh_sessions(settings: Settings, token: str | None) -> None:
    status, payload = api_request(
        settings, "GET", "/api/v1/qa/sessions", token=token
    )
    if status == 200 and isinstance(payload, list):
        st.session_state.sessions = payload
        current_id = st.session_state.session_id
        if current_id and not any(
            str(item.get("id")) == str(current_id) for item in payload
        ):
            # 当前会话已在服务端消失：清空消息，避免下一次提问时把旧对话
            # 与新建会话的回答混排。
            st.session_state.session_id = None
            st.session_state.messages = []
    else:
        st.error(api_error_message(payload))


def _create_session(
    settings: Settings, token: str | None, *, title: str = "新建会话"
) -> None:
    status, payload = api_request(
        settings,
        "POST",
        "/api/v1/qa/sessions",
        token=token,
        json={"title": title},
    )
    if status == 200 and isinstance(payload, dict) and payload.get("id"):
        sessions = list(st.session_state.sessions)
        if not any(
            str(item.get("id")) == str(payload["id"]) for item in sessions
        ):
            sessions.insert(0, payload)
        st.session_state.sessions = sessions
        st.session_state.session_id = payload["id"]
        st.session_state.messages = []
        st.session_state.pop("_qs_temp_explicit", None)
        _sync_session_param(str(payload["id"]))
    else:
        st.error(api_error_message(payload))


def _session_picker(settings: Settings, token: str | None) -> None:
    sessions = list(st.session_state.sessions)
    labels = [_TEMP_SESSION_LABEL] + [_session_label(item) for item in sessions]
    current_id = st.session_state.session_id
    index = 0
    if current_id:
        for position, item in enumerate(sessions, start=1):
            if str(item.get("id")) == str(current_id):
                index = position
                break
    choice = st.selectbox(
        "会话",
        labels,
        index=min(index, len(labels) - 1),
        label_visibility="collapsed",
    )
    if choice == _TEMP_SESSION_LABEL:
        if st.session_state.session_id is not None:
            # 从已保存会话切到临时对话：旧消息必须清空，否则会与新一次的
            # 无状态问答混排并造成「临时对话仍显示历史」的误解。
            st.session_state.messages = []
        st.session_state.session_id = None
        st.session_state["_qs_temp_explicit"] = True
        _sync_session_param(None)
        return
    selected = sessions[labels.index(choice) - 1]
    selected_id = str(selected.get("id"))
    if selected_id == str(st.session_state.session_id or ""):
        return
    st.session_state.session_id = selected_id
    st.session_state.pop("_qs_temp_explicit", None)
    _sync_session_param(selected_id)
    status, payload = api_request(
        settings,
        "GET",
        f"/api/v1/qa/sessions/{selected_id}/messages",
        token=token,
    )
    if status == 200 and isinstance(payload, list):
        st.session_state.messages = payload
        _queue_scroll_bottom()
    else:
        st.session_state.messages = []
        st.error(api_error_message(payload))


def _render_current_session() -> None:
    session_id = st.session_state.session_id
    sessions = list(st.session_state.sessions)
    current = next(
        (item for item in sessions if str(item.get("id")) == str(session_id)),
        None,
    )
    if session_id:
        title = _session_title(current) if current else "当前会话"
        st.markdown(
            '<div class="fs-session-current">'
            '<span class="fs-session-current__dot" aria-hidden="true"></span>'
            "<div>"
            f'<div class="fs-session-current__title">{html.escape(title)}</div>'
            f'<div class="fs-session-current__meta">当前会话 · '
            f"{html.escape(str(session_id)[:8])}</div>"
            "</div></div>",
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            '<div class="fs-session-current fs-session-current--temp">'
            '<span class="fs-session-current__dot" aria-hidden="true"></span>'
            "<div>"
            '<div class="fs-session-current__title">临时对话</div>'
            '<div class="fs-session-current__meta">不保存历史 · 单次问答</div>'
            "</div></div>",
            unsafe_allow_html=True,
        )


def _delete_session_zone(settings: Settings, token: str | None) -> None:
    session_id = st.session_state.session_id
    with st.popover(
        "删除当前会话",
        icon=":material/delete:",
        type="tertiary",
        width="stretch",
        disabled=not session_id,
        key="fs-delete-popover",
        help="删除后不可恢复" if session_id else "请先选择或新建会话",
    ):
        st.markdown(
            '<div class="fs-danger__title">危险操作</div>', unsafe_allow_html=True
        )
        st.caption("删除后该会话及其历史消息不可恢复，仅影响你自己的会话。")
        confirm = st.checkbox(
            "我确认删除当前会话",
            key=f"fs-delete-confirm-{session_id or 'none'}",
        )
        if st.button(
            "确认删除",
            key="fs-delete-confirm-button",
            width="stretch",
            disabled=not confirm,
        ):
            status, payload = api_request(
                settings,
                "DELETE",
                f"/api/v1/qa/sessions/{session_id}",
                token=token,
            )
            if status == 200:
                st.session_state.sessions = [
                    item
                    for item in st.session_state.sessions
                    if str(item.get("id")) != str(session_id)
                ]
                st.session_state.session_id = None
                st.session_state.messages = []
                _sync_session_param(None)
                st.rerun()
            else:
                st.error(api_error_message(payload))


def _render_identity_zone(settings: Settings, auth: dict) -> None:
    """登录态区块：当前用户名/角色与退出按钮（T0-3 登录 UI）。"""
    st.markdown('<div class="fs-side-label">登录身份</div>', unsafe_allow_html=True)
    username = str(auth.get("username") or "")
    role = str(auth.get("role") or "")
    role_text = _ROLE_LABELS.get(role, role or "—")
    st.caption(f"{username} · 角色 {role_text}")
    if st.button(
        "退出登录",
        icon=":material/logout:",
        type="tertiary",
        width="stretch",
    ):
        _handle_logout(settings)


def _render_sidebar(settings: Settings) -> str | None:
    """渲染侧栏并返回当前会话令牌（登录后仅身份区与会话管理）。"""
    auth = _auth_state()
    token = _auth_token()
    with st.sidebar:
        brand.render_compact_brand(subtitle="问答端 · 金融知识对话")

        _render_identity_zone(settings, auth)

        st.markdown(
            '<div class="fs-side-label">会话</div>', unsafe_allow_html=True
        )
        col_new, col_refresh = st.columns(2)
        with col_new:
            if st.button(
                "新建",
                icon=":material/add:",
                width="stretch",
                help="创建一个可保留历史的会话",
            ):
                _create_session(settings, token)
        with col_refresh:
            if st.button(
                "刷新",
                icon=":material/refresh:",
                type="tertiary",
                width="stretch",
                help="重新拉取会话列表",
            ):
                _refresh_sessions(settings, token)

        if st.session_state.sessions:
            _session_picker(settings, token)
        else:
            st.caption("暂无历史会话 · 点击「刷新」加载，或「新建」开始")
        _render_current_session()
        _delete_session_zone(settings, token)

        st.divider()
        st.markdown(
            f'<div class="fs-side-foot">API · '
            f"{html.escape(settings.api_base_url)}</div>",
            unsafe_allow_html=True,
        )
    return token


# ---------------------------------------------------------------------------
# 对话渲染
# ---------------------------------------------------------------------------
def _format_latency(latency_ms: object) -> str:
    try:
        value = float(latency_ms)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    if value >= 1000:
        return f"耗时 {value / 1000:.1f} s"
    return f"耗时 {value:.0f} ms"


def _render_refusal(message: dict) -> None:
    """拒答是产品能力：中性说明原因，并给下一步建议，不使用红色报错。"""
    reason_code = str(message.get("refusal_reason") or "")
    reason = _REASON_LABELS.get(reason_code, "证据不足")
    content = str(message.get("content") or "").strip()
    body = (
        html.escape(content)
        if content
        else "当前语料中没有足够依据支撑该问题。"
    )
    st.markdown(
        '<div class="fs-refusal" role="status">'
        '<div class="fs-refusal__head">'
        '<span class="fs-refusal__mark" aria-hidden="true">–</span>'
        "<span>未生成回答</span>"
        '<span class="fs-refusal__tag">已拒答</span>'
        "</div>"
        f'<p class="fs-refusal__reason">{body}</p>'
        f'<div class="fs-refusal__reason-meta">原因 · {html.escape(reason)}</div>'
        '<div class="fs-refusal__next"><b>下一步建议</b><ul>'
        "<li>换一种问法：补充标的名称、报告期或指标口径。</li>"
        "<li>如确信语料中已有答案，请联系管理员补充语料或检查访问权限。</li>"
        "</ul></div></div>",
        unsafe_allow_html=True,
    )


def _answer_head_html(count: int, *, streaming: bool = False) -> str:
    """答案头部（SATURN 标识 + 引用计数；流式期间显示生成态）。"""
    if streaming:
        status_text = "正在检索证据并生成…"
    else:
        status_text = f"已核验 <b>{count}</b> 条引用" if count else "未附引用来源"
    return (
        '<div class="fs-answer-head">'
        '<span class="fs-dot" aria-hidden="true"></span>'
        '<span class="fs-answer-head__brand">SATURN</span>'
        f"<span>{status_text}</span></div>"
    )


def _render_assistant(
    message: dict,
    *,
    key_prefix: str,
    settings: Settings | None = None,
    token: str | None = None,
) -> None:
    if message.get("error"):
        st.error(str(message.get("content") or "回答生成失败，请稍后重试。"))
        return
    if message.get("refused"):
        _render_refusal(message)
    else:
        citations = _to_citations(message.get("citations") or [])
        st.markdown(_answer_head_html(len(citations)), unsafe_allow_html=True)
        content = str(message.get("content") or "")
        if content:
            st.markdown(content)
        render_citations(
            citations,
            key_prefix=key_prefix,
            settings=settings,
            token=token,
        )
    latency = _format_latency(message.get("latency_ms"))
    if latency:
        st.caption(latency)


def _render_message(
    message: dict,
    *,
    key_prefix: str,
    settings: Settings | None = None,
    token: str | None = None,
) -> None:
    role = str(message.get("role") or "assistant")
    if role == "user":
        with st.chat_message("user"):
            st.markdown(str(message.get("content") or ""))
        return
    with st.chat_message("assistant", avatar=_ASSISTANT_AVATAR):
        _render_assistant(
            message,
            key_prefix=key_prefix,
            settings=settings,
            token=token,
        )


def _queue_prompt(prompt: str) -> None:
    """提交问题：先落用户消息并锁定交互框，下一轮再执行阻塞检索。"""
    text = prompt.strip()
    if not text:
        return
    st.session_state.messages.append({"role": "user", "content": text})
    st.session_state["_qa_pending"] = {
        "prompt": text,
        "session_id": st.session_state.session_id,
    }
    _queue_scroll_bottom()
    st.rerun()


def _session_title_from_prompt(prompt: str) -> str:
    first_line = prompt.strip().splitlines()[0].strip() if prompt.strip() else ""
    return first_line[:24] or "新建会话"


def _submit_prompt(settings: Settings, token: str | None, prompt: str) -> None:
    """默认对话首次提问时自动建立可恢复会话；显式临时对话除外。"""
    if (
        token
        and st.session_state.get("session_id") is None
        and not st.session_state.get("_qs_temp_explicit")
    ):
        _create_session(
            settings, token, title=_session_title_from_prompt(prompt)
        )
    _queue_prompt(prompt)


def _resolve_pending(settings: Settings, token: str | None) -> None:
    """忙碌轮：调用问答 API，结束后清除待办并重绘完整对话。"""
    pending = st.session_state.get("_qa_pending")
    if isinstance(pending, dict):
        prompt = str(pending.get("prompt") or "").strip()
        session_id = pending.get("session_id") or st.session_state.session_id
    else:
        prompt = str(pending or "").strip()
        session_id = st.session_state.session_id
    if not prompt:
        st.session_state.pop("_qa_pending", None)
        st.rerun()

    if getattr(settings, "stream_enable", True):
        assistant_message = _stream_pending(settings, token, prompt, session_id)
    else:
        if session_id:
            status, payload = api_request(
                settings,
                "POST",
                f"/api/v1/qa/sessions/{session_id}/messages",
                token=token,
                json={"question": prompt},
            )
        else:
            status, payload = api_request(
                settings,
                "POST",
                "/api/v1/qa/ask",
                token=token,
                json={"question": prompt},
            )
        if status != 200 or not isinstance(payload, dict):
            assistant_message = {
                "role": "assistant",
                "content": f"回答生成失败：{api_error_message(payload)}",
                "error": True,
            }
        else:
            assistant_message = {
                "role": "assistant",
                "content": payload.get("answer", ""),
                "citations": payload.get("citations", []),
                "refused": payload.get("refused", False),
                "refusal_reason": payload.get("refusal_reason"),
                "latency_ms": payload.get("latency_ms"),
            }
    st.session_state.messages.append(assistant_message)
    st.session_state.pop("_qa_pending", None)
    _queue_scroll_bottom()
    st.rerun()


def _stream_pending(
    settings: Settings,
    token: str | None,
    prompt: str,
    session_id: str | None,
) -> dict:
    """流式消费 /qa/stream 并即时渲染（T0-5）。

    加载反馈仍落在输入框（busy CSS，本函数执行期间输入框保持禁用）；
    正文用 ``st.write_stream`` 增量渲染，终止帧到达后补引用/拒答/时延。
    返回待落库的 assistant 消息（由 ``_resolve_pending`` 统一入 state）。
    """
    holder: dict[str, object] = {}
    key_prefix = f"fs-cite-stream-{len(st.session_state.messages)}"

    def _deltas():
        for kind, payload in stream_ask(
            settings, prompt, session_id, token=token
        ):
            if kind == "delta":
                yield str(payload)
            elif kind == "done":
                holder["done"] = payload
            elif kind == "error":
                holder["error"] = str(payload)

    with st.chat_message("assistant", avatar=_ASSISTANT_AVATAR):
        head = st.empty()
        head.markdown(_answer_head_html(0, streaming=True), unsafe_allow_html=True)
        streamed = str(st.write_stream(_deltas()) or "")
        error = holder.get("error")
        if error:
            head.empty()
            st.error(str(error))
            return {"role": "assistant", "content": str(error), "error": True}
        done = holder.get("done")
        if not isinstance(done, dict):
            done = {"content": streamed}
        content = str(done.get("content") or streamed or "")
        if not streamed and content:
            # 回退非流式/无增量：一次性渲染完整正文。
            st.markdown(content)
        citations = done.get("citations") or []
        message = {
            "role": "assistant",
            "content": content,
            "citations": citations,
            "refused": bool(done.get("refused")),
            "refusal_reason": done.get("refusal_reason"),
            "latency_ms": done.get("latency_ms"),
        }
        if message["refused"]:
            head.empty()
            _render_refusal(message)
        else:
            head.markdown(
                _answer_head_html(len(citations)), unsafe_allow_html=True
            )
            render_citations(
                _to_citations(citations),
                key_prefix=key_prefix,
                settings=settings,
                token=token,
            )
            latency = _format_latency(message.get("latency_ms"))
            if latency:
                st.caption(latency)
    return message


def _render_empty_state(settings: Settings, token: str | None) -> None:
    st.markdown(
        '<div class="fs-empty">'
        '<div class="fs-empty__eyebrow">开始提问</div>'
        '<p class="fs-empty__text">可以询问财报指标、研报观点、公告要点或监管条款；'
        "回答会附带可核验的原文引用。</p>"
        "</div>",
        unsafe_allow_html=True,
    )
    with st.container(key="fs-suggestions"):
        columns = st.columns(2)
        for index, question in enumerate(_SUGGESTIONS):
            with columns[index % 2]:
                if st.button(
                    question,
                    key=f"fs-suggestion-{index}",
                    width="stretch",
                    wrap=True,
                ):
                    _submit_prompt(settings, token, question)


# ---------------------------------------------------------------------------
# 页面入口
# ---------------------------------------------------------------------------
def main() -> None:
    st.set_page_config(
        page_title="FinRAG-Saturn · 金融知识问答",
        page_icon=brand.app_icon(),
        layout="wide",
        initial_sidebar_state="auto",
    )
    theme.inject_theme()

    settings = load_app_settings()
    _init_state()
    _flush_cookie_op()
    if not _require_login(settings):
        return
    _restore_from_query(settings)
    busy = bool(st.session_state.get("_qa_pending"))
    if busy:
        _inject_busy_css()
    token = _render_sidebar(settings)

    brand.render_brand_header(
        eyebrow="FINANCE · RETRIEVAL · ANSWERS",
        title_prefix="FinRAG",
        title_accent="Saturn",
        tagline="问答端 · 分层知识 · 多级检索 · 可溯源问答",
        chips=("引用溯源", "拒答机制", "私有化合规"),
    )
    st.markdown(
        '<div class="fs-disclaimer">'
        '<span class="fs-disclaimer__label">免责声明</span>'
        f"<span>{html.escape(settings.disclaimer_text)}</span></div>",
        unsafe_allow_html=True,
    )

    for index, message in enumerate(st.session_state.messages):
        _render_message(
            message,
            key_prefix=f"fs-cite-msg-{index}",
            settings=settings,
            token=token,
        )

    if not st.session_state.messages and not busy:
        _render_empty_state(settings, token)

    _flush_scroll_bottom_op()

    prompt = st.chat_input(
        "正在检索证据并核验引用…"
        if busy
        else "输入金融问题，支持财报、研报、公告与监管文件…",
        disabled=busy,
    )

    if busy:
        _resolve_pending(settings, token)
        return

    if prompt:
        _submit_prompt(settings, token, prompt)


# streamlit run 以 __main__ 执行本脚本；标准 guard 让测试可安全 import 本模块。
if __name__ == "__main__":
    main()
