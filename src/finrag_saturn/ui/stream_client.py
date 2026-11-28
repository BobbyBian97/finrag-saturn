"""Streamlit 问答端 SSE 流式客户端（T0-5）。

本模块不 import streamlit（可在任意测试环境解析）；qa_app.py 的接线点说明：

- 调用形态：替换 qa_app.py `_consume_pending` 中的两处非流式 POST
  （无会话 ``/api/v1/qa/ask`` / 有会话 ``/api/v1/qa/sessions/{id}/messages``），
  统一为 ``stream_ask(settings, prompt, session_id, token=..., user=...)``——
  服务端 ``/api/v1/qa/stream`` 与 ``/ask`` 同样支持 session_id 复用会话历史。
- 登录 token：按项目约定从 ``st.session_state`` 取（登录会话 token 只存
  session_state，不落 Cookie）；T0-3 登录合入前传 ``None``，继续用
  ``X-FinRAG-User`` 旧协议（``user`` 参数）。
- 加载反馈：按项目既有约定显示在聊天输入框上（chat_input 区域的进度提示），
  不使用右上角 Running 状态；流式期间用 ``st.write_stream`` 消费 delta 即可。
- 消费契约：生成器产出
  ``("delta", text)`` / ``("done", payload)`` / ``("error", msg)``；
  ``("fallback", None)`` 仅在服务端无流式端点（连接失败/404）而回退非流式
  ``/qa/ask`` 时先产出一次，此时完整回复在随后的 done.payload 中。
  refusal 事件同样映射为 ``("done", payload)``（payload.refused=True、
  payload.content 为拒答话术），UI 走既有拒答渲染分支。
- 重复落库防护：服务端已回 ``meta`` 后连接中断（问题已先落会话），回退
  ``/qa/ask`` 时携带 ``persist_question=false``，避免同一问题二次入会话。
"""
from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx

from finrag_saturn.config import Settings
from finrag_saturn.ui.api_client import api_error_message, api_request

_DEFAULT_READ_TIMEOUT = 180.0


def stream_ask(
    settings: Settings,
    question: str,
    session_id: str | None = None,
    token: str | None = None,
    *,
    user: str | None = None,
) -> Iterator[tuple[str, Any]]:
    """流式问答生成器：产出 ("delta", text)/("done", payload)/("error", msg)。

    连接失败或 404（服务端未部署流式端点）时回退非流式 /qa/ask：先产出
    ``("fallback", None)``，再产出 ``("done", payload)``，保证 UI 始终可用。
    """
    url = f"{settings.api_base_url.rstrip('/')}/api/v1/qa/stream"
    headers: dict[str, str] = {"Accept": "text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if user:
        headers["X-FinRAG-User"] = user
    read_timeout = float(getattr(settings, "stream_read_timeout", _DEFAULT_READ_TIMEOUT))
    timeout = httpx.Timeout(
        connect=5.0, read=max(read_timeout, _DEFAULT_READ_TIMEOUT), write=10.0, pool=5.0
    )
    sent_delta = False
    got_meta = False
    got_terminal = False
    try:
        with httpx.stream(
            "POST", url, headers=headers, json={"question": question, "session_id": session_id},
            timeout=timeout,
        ) as response:
            if response.status_code != 200:
                if response.status_code == 404:
                    # 流式端点未部署：回退非流式，保证 UI 可用。
                    # 服务端从未收到该问题，回退需正常落库。
                    yield from _fallback_ask(
                        settings, question, session_id, token, user,
                        persist_question=True,
                    )
                    return
                yield ("error", _status_error(response.status_code))
                return
            for name, data in _sse_events(response.iter_text()):
                if name == "meta":
                    # 仅确认连接；但标记「服务端已接手」，影响回退落库语义。
                    got_meta = True
                elif name == "delta" and isinstance(data.get("text"), str):
                    sent_delta = True
                    yield ("delta", data["text"])
                elif name in {"refusal", "done"}:
                    got_terminal = True
                    yield ("done", data)
                elif name == "error":
                    yield ("error", str(data.get("message") or "流式回答失败"))
                    return
            # 正常 EOF 但从未收到 done/refusal：代理截断或服务端异常收尾，
            # 不得把半截答案当作完整回答渲染。
            if not got_terminal:
                yield ("error", "流式回答异常结束：未收到终止帧")
                return
    except httpx.HTTPError as exc:
        # 终止帧已交付：尾部传输异常不影响已完成的回答。
        if got_terminal:
            return
        # 已产出 delta 后中断 → 报错不回退，避免重复渲染。
        if sent_delta:
            yield ("error", f"流式连接中断：{exc}")
            return
        # 连接阶段失败 → 回退非流式 /qa/ask 保证 UI 可用。若已收到 meta，
        # 说明服务端已先落用户问题，回退不得二次落库（persist_question=False）。
        yield ("fallback", None)
        yield from _fallback_events(
            settings,
            question,
            session_id,
            token,
            user,
            exc,
            persist_question=not got_meta,
        )


def _fallback_ask(
    settings: Settings,
    question: str,
    session_id: str | None,
    token: str | None,
    user: str | None,
    *,
    persist_question: bool,
) -> Iterator[tuple[str, Any]]:
    """非流式回退：/qa/ask 结果整形为 done 载荷（content ← answer）。"""
    yield ("fallback", None)
    yield from _fallback_events(
        settings, question, session_id, token, user, None,
        persist_question=persist_question,
    )


def _fallback_events(
    settings: Settings,
    question: str,
    session_id: str | None,
    token: str | None,
    user: str | None,
    exc: Exception | None,
    *,
    persist_question: bool,
) -> Iterator[tuple[str, Any]]:
    # 非流式回退也要覆盖 rerank/冷载：沿用流读超时，且不低于总超时。
    fallback_timeout = max(
        float(getattr(settings, "timeout", _DEFAULT_READ_TIMEOUT)),
        float(getattr(settings, "stream_read_timeout", _DEFAULT_READ_TIMEOUT)),
    )
    status, payload = api_request(
        settings,
        "POST",
        "/api/v1/qa/ask",
        user=user,
        token=token,
        timeout=fallback_timeout,
        json={
            "question": question,
            "session_id": session_id,
            "persist_question": persist_question,
        },
    )
    if status != 200 or not isinstance(payload, dict):
        detail = api_error_message(payload)
        if exc is not None:
            detail = f"{detail}（流式连接失败：{exc}）"
        yield ("error", f"回答生成失败：{detail}")
        return
    yield (
        "done",
        {
            "content": str(payload.get("answer") or ""),
            "citations": payload.get("citations", []),
            "refused": bool(payload.get("refused", False)),
            "refusal_reason": payload.get("refusal_reason"),
            "latency_ms": payload.get("latency_ms"),
            "disclaimer": payload.get("disclaimer", ""),
            "session_id": payload.get("session_id", session_id),
        },
    )


def _status_error(status: int) -> str:
    if status in {401, 403}:
        return "登录状态已失效，请重新进入问答端。"
    return f"流式回答失败（HTTP {status}）"


def _sse_events(chunks: Iterator[str]) -> Iterator[tuple[str, dict]]:
    """SSE 解析：缓冲跨 TCP 分片拼接，以空行分帧。

    一个事件可能被拆到多个 TCP 分片（``iter_text`` 任意边界），必须先
    缓冲再按 ``\\n\\n`` 分帧；帧内解析 ``event:``/``data:`` 字段。
    """
    buffer = ""
    for chunk in chunks:
        buffer += chunk
        while "\n\n" in buffer:
            frame, buffer = buffer.split("\n\n", 1)
            parsed = _parse_frame(frame)
            if parsed is not None:
                yield parsed
    if buffer.strip():
        parsed = _parse_frame(buffer)
        if parsed is not None:
            yield parsed


def _parse_frame(frame: str) -> tuple[str, dict] | None:
    name = ""
    data_lines: list[str] = []
    for line in frame.split("\n"):
        if not line or line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            name = value.strip()
        elif field == "data":
            data_lines.append(value)
    if not data_lines:
        return None
    try:
        data = json.loads("\n".join(data_lines))
    except json.JSONDecodeError:
        return None
    return name, data if isinstance(data, dict) else {"text": str(data)}
