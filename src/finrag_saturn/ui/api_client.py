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
    user: str,
    **kwargs: Any,
) -> tuple[int, Any]:
    """返回 (status_code, json|text)；网络异常返回 (0, 错误信息)。"""
    url = f"{settings.api_base_url.rstrip('/')}{path}"
    try:
        response = httpx.request(
            method,
            url,
            headers={"X-FinRAG-User": user},
            timeout=settings.timeout,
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
