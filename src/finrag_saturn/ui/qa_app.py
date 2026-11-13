"""问答端入口（Streamlit）：会话管理 + 引用溯源 + 拒答提示，全部经 REST API。

启动：
    python -m streamlit run src/finrag_saturn/ui/qa_app.py
"""
from __future__ import annotations

import hmac
import os

import streamlit as st

from finrag_saturn.config import Settings
from finrag_saturn.types import Citation
from finrag_saturn.ui.api_client import api_error_message, api_request
from finrag_saturn.ui.components.citations import render_citations


def _check_access_token() -> bool:
    """访问令牌校验；未设置 FINRAG_ACCESS_TOKEN 时放行（纯本机开发）。"""
    expected = os.environ.get("FINRAG_ACCESS_TOKEN", "").strip()
    if not expected or st.session_state.get("_token_ok"):
        return True
    provided = str(st.query_params.get("token", "") or "").strip()
    if provided and hmac.compare_digest(provided, expected):
        st.session_state["_token_ok"] = True
        return True
    st.title("FinRAG-Saturn · 访问验证")
    st.caption("请输入访问令牌后进入问答系统")
    token = st.text_input("访问令牌", type="password")
    if st.button("进入", type="primary") and token:
        if hmac.compare_digest(token.strip(), expected):
            st.session_state["_token_ok"] = True
            st.rerun()
        else:
            st.error("令牌无效")
    return False


def _to_citations(items: list[dict]) -> list[Citation]:
    return [
        Citation(
            doc_id=item.get("doc_id", ""),
            title=item.get("title", ""),
            page=item.get("page"),
            section=item.get("section"),
            snippet=item.get("snippet", ""),
        )
        for item in items
    ]


def _render_message(message: dict) -> None:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])
        if message.get("refused"):
            st.warning(f"已拒答（原因：{message.get('refusal_reason') or '证据不足'}）")
        render_citations(_to_citations(message.get("citations", [])))
        if message.get("latency_ms"):
            st.caption(f"耗时 {message['latency_ms']:.0f} ms")


def main() -> None:
    st.set_page_config(page_title="FinRAG-Saturn 问答", page_icon="🪐", layout="centered")
    if not _check_access_token():
        return
    settings = Settings.from_env()

    st.title("FinRAG-Saturn · 金融知识问答")
    st.caption("深空金环 · 金融级可信问答（引用溯源 · 拒答机制 · 私有化合规）")
    st.info(settings.disclaimer_text)

    st.session_state.setdefault("user", "admin")
    st.session_state.setdefault("sessions", [])
    st.session_state.setdefault("session_id", None)
    st.session_state.setdefault("messages", [])

    with st.sidebar:
        st.session_state.user = st.text_input("用户名", value=st.session_state.user)
        user = str(st.session_state.user).strip() or "anonymous"

        if st.button("刷新会话列表", use_container_width=True):
            status, payload = api_request(settings, "GET", "/api/v1/qa/sessions", user=user)
            if status == 200:
                st.session_state.sessions = payload
            else:
                st.error(api_error_message(payload))

        if st.button("新建会话", use_container_width=True):
            status, payload = api_request(
                settings,
                "POST",
                "/api/v1/qa/sessions",
                user=user,
                json={"title": "新建会话"},
            )
            if status == 200:
                st.session_state.session_id = payload["id"]
                st.session_state.messages = []
            else:
                st.error(api_error_message(payload))

        session_options = ["（不保存会话）"] + [
            f"{item['title'] or item['id'][:8]} · {item['id'][:8]}"
            for item in st.session_state.sessions
        ]
        choice = st.selectbox("会话", session_options)
        if choice != "（不保存会话）":
            index = session_options.index(choice) - 1
            selected_id = st.session_state.sessions[index]["id"]
            if selected_id != st.session_state.session_id:
                st.session_state.session_id = selected_id
                status, payload = api_request(
                    settings,
                    "GET",
                    f"/api/v1/qa/sessions/{selected_id}/messages",
                    user=user,
                )
                st.session_state.messages = payload if status == 200 else []
        else:
            st.session_state.session_id = None

        if st.session_state.session_id and st.button("删除当前会话", use_container_width=True):
            api_request(
                settings,
                "DELETE",
                f"/api/v1/qa/sessions/{st.session_state.session_id}",
                user=user,
            )
            st.session_state.session_id = None
            st.session_state.messages = []
            st.rerun()

    for message in st.session_state.messages:
        _render_message(message)

    prompt = st.chat_input("请输入您的问题")
    if not prompt:
        return

    user_message = {"role": "user", "content": prompt}
    st.session_state.messages.append(user_message)
    _render_message(user_message)

    session_id = st.session_state.session_id
    if session_id:
        status, payload = api_request(
            settings,
            "POST",
            f"/api/v1/qa/sessions/{session_id}/messages",
            user=user,
            json={"question": prompt},
        )
    else:
        status, payload = api_request(
            settings, "POST", "/api/v1/qa/ask", user=user, json={"question": prompt}
        )

    if status != 200:
        st.error(api_error_message(payload))
        return

    assistant_message = {
        "role": "assistant",
        "content": payload.get("answer", ""),
        "citations": payload.get("citations", []),
        "refused": payload.get("refused", False),
        "refusal_reason": payload.get("refusal_reason"),
        "latency_ms": payload.get("latency_ms"),
    }
    st.session_state.messages.append(assistant_message)
    _render_message(assistant_message)


main()
