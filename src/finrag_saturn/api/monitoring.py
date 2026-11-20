"""链路监控 ASGI 中间件：请求级追踪、指标与结构化访问日志。

请求头约定：
- ``X-Trace-Id`` / ``X-Request-Id``：透传入站链路 ID（网关/前端关联）
- ``X-FinRAG-Trace: 1``：强制采样（排查低采样环境中的单次请求）
"""
from __future__ import annotations

import logging
import time

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from finrag_saturn.observability import monitor
from finrag_saturn.observability.tracing import TraceHandle

logger = logging.getLogger("finrag.access")

_FORCE_VALUES = {"1", "true", "yes", "on"}

# 访问日志 user 字段的防注入上限：X-FinRAG-User 可被客户端任意伪造，
# 只保留可打印字符并截断，杜绝换行伪造日志行 / 超长灌水（dev 回退身份
# 本就仅用于本地联调，截断不影响排障语义）。
_LOG_VALUE_MAX = 64


def sanitize_log_value(raw: str | None, *, max_len: int = _LOG_VALUE_MAX) -> str:
    """请求头 → 结构化日志字段的统一清洗：去控制字符、截断。"""
    if not raw:
        return "-"
    cleaned = "".join(ch for ch in raw if ch.isprintable()).strip()
    return cleaned[:max_len] or "-"


class MonitoringMiddleware:
    """纯 ASGI 中间件；监控关闭时直接透传，无额外开销。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not monitor.enabled:
            await self.app(scope, receive, send)
            return

        headers: dict[str, str] = {}
        for key, value in scope.get("headers", []):
            headers[key.decode("latin-1").lower()] = value.decode("latin-1")

        method = scope.get("method", "")
        path = scope.get("path", "")
        incoming_trace_id = headers.get("x-trace-id") or headers.get("x-request-id")
        force = headers.get("x-finrag-trace", "").strip().lower() in _FORCE_VALUES
        route_path = "unmatched"
        status_code = 500
        active_trace: TraceHandle | None = None
        started = time.perf_counter()
        monitor.metrics.inc_gauge("finrag_inflight_requests")

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                if active_trace is not None:
                    MutableHeaders(scope=message).append(
                        "X-Trace-Id", active_trace.trace_id
                    )
            await send(message)

        try:
            with monitor.trace(
                "http.request",
                trace_id=incoming_trace_id,
                force=force,
                method=method,
                path=path,
            ) as trace:
                active_trace = trace
                await self.app(scope, receive, send_wrapper)
                route = scope.get("route")
                route_path = getattr(route, "path", None) or "unmatched"
                trace.set_attribute("route", route_path)
                trace.set_attribute("status_code", status_code)
                if status_code >= 500:
                    trace.mark_error(f"HTTP {status_code}")
        except Exception:
            monitor.metrics.inc_counter(
                "finrag_http_errors_total", labels=(("method", method),)
            )
            logger.exception("http_request_failed %s %s", method, path)
            raise
        finally:
            duration_ms = (time.perf_counter() - started) * 1000
            labels = (
                ("method", method),
                ("path", route_path),
                ("status", str(status_code)),
            )
            monitor.metrics.inc_counter("finrag_http_requests_total", labels=labels)
            monitor.metrics.observe(
                "finrag_http_request_duration_seconds", duration_ms / 1000.0, labels
            )
            monitor.metrics.dec_gauge("finrag_inflight_requests")
            logger.info(
                "http_request %s %s %s %.1fms",
                method,
                path,
                status_code,
                duration_ms,
                extra={
                    "event": "http_request",
                    "trace_id": (
                        active_trace.trace_id if active_trace is not None else "-"
                    ),
                    "method": method,
                    "path": path,
                    "route": route_path,
                    "status": status_code,
                    "duration_ms": round(duration_ms, 1),
                    "user": sanitize_log_value(headers.get("x-finrag-user")),
                },
            )
