"""浏览器侧状态：同文档脚本执行与低价值 Cookie 工具。

Streamlit 的 ``st.session_state`` 绑定在 websocket 会话上，浏览器刷新会创建
新会话并清空状态。这里用 ``st.context.cookies`` 读取「初始请求」携带的
Cookie，并通过同文档脚本（``st.html``，旧版回退 iframe）写入/清除 Cookie
或在页面内执行脚本（问答端用它把主区滚动到最新消息）。

安全边界（T0-4 / 刷新保持登录）：脚本写入的 Cookie 无法设为 HttpOnly，
因此只允许保存低价值数据。**管理端登录 token 与问答端登录 token 一律只存
``st.session_state`` 与服务端句柄表（``session_vault.SessionVault``），不落
任何 JS 可读 Cookie**。浏览器 Cookie 只保存不透明会话句柄 SID
（``fs_qa_sid`` / ``fs_admin_sid``，会话 Cookie，随浏览器关闭失效）；
刷新时服务端以 SID 换回 token 并经 ``GET /api/v1/auth/me`` 复核，SID 泄露
只能在对应 Streamlit 进程内冒用登录态、不能调用 API，进程重启后全部失效。
历史遗留的 ``finrag_admin_token`` Cookie 由管理端在登录/退出时下发清除
脚本移除。管理端应仅经 TLS 访问，以降低 Cookie 被截获或窃取的风险。
"""
from __future__ import annotations

import json
from urllib.parse import quote, unquote

import streamlit as st


def run_script(script: str) -> None:
    """在当前页面执行脚本；旧版 Streamlit 回退到 components.html。"""
    html = getattr(st, "html", None)
    if html is not None:
        try:
            html(script, width="content", unsafe_allow_javascript=True)
            return
        except TypeError:  # pragma: no cover - 旧版不支持 unsafe_allow_javascript
            pass
    import streamlit.components.v1 as components  # pragma: no cover

    components.html(script, height=0)  # pragma: no cover


def read_cookie(name: str) -> str:
    """读取初始 HTTP 请求携带的 Cookie；无请求上下文（如测试）返回空串。"""
    try:
        value = st.context.cookies.get(name)
    except Exception:  # pragma: no cover - 仅在无脚本运行上下文时触发
        return ""
    if not isinstance(value, str) or not value:
        return ""
    return unquote(value)


def set_cookie(name: str, value: str, *, max_age: int | None = None) -> None:
    """写入会话 Cookie；``max_age`` 为空时随浏览器关闭失效。"""
    cookie = f"{name}={quote(value, safe='')}; path=/; SameSite=Lax"
    if max_age is not None:
        cookie += f"; max-age={max(0, int(max_age))}"
    script = (
        "<script>"
        f"document.cookie={json.dumps(cookie)}"
        "+(location.protocol==='https:'?'; Secure':'');"
        "</script>"
    )
    run_script(script)


def delete_cookie(name: str) -> None:
    """删除 Cookie（同 path，max-age=0）。"""
    script = (
        "<script>"
        f"document.cookie={json.dumps(name + '=; path=/; max-age=0; SameSite=Lax')};"
        "</script>"
    )
    run_script(script)
