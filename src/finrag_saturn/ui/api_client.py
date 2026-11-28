"""Streamlit 端 REST 客户端：双前端统一走 /api/v1（FRS-RA-003 2.3）。"""
from __future__ import annotations

from typing import Any

import httpx

from finrag_saturn.config import Settings


def api_request(
    settings: Settings,
    method: str,
    path: str,
    *,
    user: str | None = None,
    token: str | None = None,
    **kwargs: Any,
) -> tuple[int, Any]:
    """返回 (status_code, json|text)；网络异常返回 (0, 错误信息)。

    ``user`` 发送 X-FinRAG-User（问答端旧协议）；``token`` 发送
    ``Authorization: Bearer``（管理端登录会话）。两者可同时提供，
    服务端优先 Bearer。
    """
    url = f"{settings.api_base_url.rstrip('/')}{path}"
    timeout = kwargs.pop("timeout", settings.timeout)
    headers: dict[str, str] = {}
    if user:
        headers["X-FinRAG-User"] = user
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = httpx.request(
            method,
            url,
            headers=headers,
            timeout=timeout,
            **kwargs,
        )
    except httpx.HTTPError as exc:
        return 0, f"无法连接 API 服务（{url}）：{exc}"
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, response.text


def api_error_message(payload: Any) -> str:
    if isinstance(payload, dict):
        return str(payload.get("message") or payload.get("detail") or payload)
    return str(payload)
