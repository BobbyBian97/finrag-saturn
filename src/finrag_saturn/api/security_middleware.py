"""API 面安全中间件（T0-4）：安全响应头、按身份滑动窗口限流、CORS 白名单。

实现约束（重要）：
- 必须是**纯 ASGI 中间件**，不得使用 BaseHTTPMiddleware——后者会缓冲
  request/response 流，破坏 SSE（/api/v1/qa/stream，T0-5）的分片推送。
- SSE 响应的缓存头由端点自行声明（``Cache-Control: no-cache`` 等），本模块
  对 ``text/event-stream`` 不覆盖任何缓存相关头。
- 限流口径与 Streamlit 服务端调用的关系：问答端 UI 的 HTTP 请求全部由
  Streamlit 服务端进程转发。登录用户携带 Bearer → 按 user_id 独立计数，
  不会把全站并成一个客户端；匿名 UI 用户无任何凭证、全部经同一服务端 IP
  转发 → 共享 10 QPM 预算（实施方案 T0-4 已确认的取舍：按 IP 限流会把
  Streamlit 全站算一个客户端，故仅对匿名问答启用 IP 维度）。
- dev 兼容：仅携带 ``X-FinRAG-User`` 的旧协议请求（dev 回退身份、prod 会被
  依赖层 403 拒绝）不参与限流，避免 dev e2e 的接入/问答批次被误伤。
- 无效 Bearer（authenticate 失败）不计数：该请求会在依赖层被 401 拒绝，
  不会触达昂贵的检索/生成路径。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from http.cookies import CookieError, SimpleCookie
from math import ceil
from typing import Any

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from finrag_saturn.api.deps import SESSION_COOKIE_NAME

# 统一错误模型（与 api.app 的 FinragError 处理器同构）。
RATE_LIMIT_CODE = "RateLimitError"

_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    # 精简策略：API 服务不需要相机/麦克风/定位等权限。
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
)


def _header_map(message: dict) -> dict[bytes, bytes]:
    return {
        name.lower(): value
        for name, value in message.get("headers") or []
    }


class SecurityHeadersMiddleware:
    """注入安全响应头；API 响应 Cache-Control=no-store（不覆盖 SSE）。

    安全头按「已有则不覆盖」原则追加，允许端点自定义更强策略；
    ``/api/`` 前缀响应统一补 ``no-store``，SSE（text/event-stream）除外。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")

        async def send_wrapper(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                existing = _header_map(message)
                for name, value in _SECURITY_HEADERS:
                    if name not in existing:
                        headers.append((name, value))
                content_type = existing.get(b"content-type", b"").strip().lower()
                is_sse = content_type.startswith(b"text/event-stream")
                if (
                    path.startswith("/api/")
                    and not is_sse
                    and b"cache-control" not in existing
                ):
                    headers.append((b"cache-control", b"no-store"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


class _SlidingWindow:
    """滑动窗口计数器：window 秒内至多 limit 次，返回 (是否放行, 建议重试秒数)。"""

    def __init__(self, limit: int, window: float) -> None:
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float) -> tuple[bool, int]:
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                hits = deque()
            cutoff = now - self.window
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.limit:
                # limit ≥ 1 时 hits 必非空；保留已过期条目以计算 Retry-After。
                retry_after = max(1, ceil(hits[0] + self.window - now))
                return False, retry_after
            hits.append(now)
            self._hits[key] = hits
            return True, 0


class RateLimitMiddleware:
    """按身份滑动窗口限流。

    - 已登录用户：按 user_id 计 ``auth_cpm`` 次/分，覆盖 ``api_prefix`` 下
      全部端点（/healthz 等豁免路径除外）；身份令牌同时接受
      ``Authorization: Bearer`` 与 ``finrag_session`` Cookie（二者等价，
      不能通过省略 Bearer 绕过配额）；
    - 登录端点：按客户端 IP 独立计 ``login_per_min`` 次/分，抵御口令爆破与
      锁定 DoS；
    - 匿名（无 Bearer/Cookie 亦无 X-FinRAG-User）：按客户端 IP 计
      ``anon_qpm`` 次/分，仅作用于 ``anon_paths``（单轮问答入口）；
    - 超限返回 429 + ``Retry-After``，JSON 与统一错误模型一致。
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        auth_cpm: int,
        anon_qpm: int,
        login_per_min: int,
        anon_paths: Iterable[str],
        identity_header_enabled: bool = True,
        login_path: str = "/api/v1/auth/login",
        api_prefix: str = "/api/v1/",
        exempt_paths: Iterable[str] = ("/healthz",),
        trust_proxy: bool = False,
        container_provider: Callable[[Scope], Any] | None = None,
        window: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.api_prefix = api_prefix
        self.exempt_paths = frozenset(exempt_paths)
        self.anon_paths = frozenset(anon_paths)
        self.identity_header_enabled = identity_header_enabled
        self.login_path = login_path
        self.trust_proxy = trust_proxy
        self.container_provider = container_provider
        self._users = _SlidingWindow(auth_cpm, window)
        self._anonymous = _SlidingWindow(anon_qpm, window)
        self._login = _SlidingWindow(login_per_min, window)
        self._clock = clock

    # ---- 工具 ----

    @staticmethod
    def _request_headers(scope: Scope) -> dict[str, str]:
        return {
            name.decode("latin-1").lower(): value.decode("latin-1")
            for name, value in scope.get("headers") or []
        }

    @staticmethod
    def _bearer_token(headers: dict[str, str]) -> str | None:
        authorization = headers.get("authorization")
        if not authorization:
            return None
        scheme, _, token = authorization.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            # 格式错误的 Authorization 交给依赖层 401，不按匿名计。
            return ""
        return token

    @staticmethod
    def _cookie_token(headers: dict[str, str]) -> str | None:
        raw = headers.get("cookie")
        if not raw:
            return None
        # 必须用 Starlette 同款 SimpleCookie 解析：它能正确处理引号与
        # 同名 Cookie（后者覆盖前者）；手写 split 会把带引号的值/首个
        # 重复值拿去鉴权，与依赖层解析结果不一致，从而绕过用户配额。
        try:
            jar = SimpleCookie()
            jar.load(raw)
        except CookieError:
            return None
        morsel = jar.get(SESSION_COOKIE_NAME)
        return morsel.value if morsel is not None and morsel.value else None

    def _identity_token(self, headers: dict[str, str]) -> str | None:
        """返回请求携带的身份令牌。

        ``Authorization`` 存在时优先（含格式错误返回空串，交给依赖层 401）；
        完全缺失时才回退 Cookie。Cookie 与 Bearer 共用同一用户配额。
        """
        authorization = headers.get("authorization")
        if authorization is not None:
            return self._bearer_token(headers)
        return self._cookie_token(headers)

    def _client_ip(self, scope: Scope, headers: dict[str, str]) -> str:
        client = scope.get("client")
        ip = client[0] if client else ""
        if self.trust_proxy:
            forwarded = headers.get("x-forwarded-for", "")
            hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
            if hops:
                # 仅信任可信代理追加的最右一跳（与 deps.security_context 一致）。
                ip = hops[-1]
        return ip or "unknown"

    def _bearer_user_id(self, scope: Scope, token: str) -> str | None:
        if self.container_provider is None:
            return None
        container = self.container_provider(scope)
        if container is None:
            return None
        try:
            user, _session = container.auth.authenticate(token)
        except Exception:  # noqa: BLE001 - 无效令牌由依赖层 401，这里只做身份识别
            return None
        return user.id

    async def _reject(
        self, scope: Scope, receive: Receive, send: Send, retry_after: int
    ) -> None:
        response = JSONResponse(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            content={
                "code": RATE_LIMIT_CODE,
                "message": "请求过于频繁，请稍后重试",
                "detail": "",
            },
        )
        await response(scope, receive, send)

    # ---- ASGI ----

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")
        if not path.startswith(self.api_prefix) or path in self.exempt_paths:
            await self.app(scope, receive, send)
            return
        # CORS 预检（OPTIONS）不消耗业务配额；预检由 CORSMiddleware 更外层处理。
        if scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return

        headers = self._request_headers(scope)
        now = self._clock()

        # 登录端点：独立按 IP 限速，先于身份识别（登录请求通常无令牌）。
        if scope.get("method") == "POST" and path.rstrip("/") == self.login_path:
            ip = self._client_ip(scope, headers)
            allowed, retry_after = self._login.allow(f"ip:{ip}", now)
            if not allowed:
                await self._reject(scope, receive, send, retry_after)
                return
            await self.app(scope, receive, send)
            return

        token = self._identity_token(headers)

        if token is not None:
            if token == "":
                # 格式错误的 Authorization：交给依赖层 401。
                await self.app(scope, receive, send)
                return
            user_id = self._bearer_user_id(scope, token)
            if user_id is None:
                # 无效令牌不能成为绕过限流的通道：匿名入口仍按 IP 计配额
                # （管理端点由依赖层 401，不触达昂贵检索/生成）。
                if path in self.anon_paths:
                    ip = self._client_ip(scope, headers)
                    allowed, retry_after = self._anonymous.allow(f"ip:{ip}", now)
                    if not allowed:
                        await self._reject(scope, receive, send, retry_after)
                        return
                await self.app(scope, receive, send)
                return
            allowed, retry_after = self._users.allow(f"user:{user_id}", now)
            if not allowed:
                await self._reject(scope, receive, send, retry_after)
                return
            await self.app(scope, receive, send)
            return

        if headers.get("x-finrag-user"):
            if self.identity_header_enabled:
                # dev 旧身份头协议：为保持 dev e2e 兼容不计数。
                await self.app(scope, receive, send)
                return
            # prod：该头必被依赖层 403。若完全免限流，攻击者可用它低成本
            # 洪泛 403 并触发审计写入；因此按匿名 IP 配额计数。
            ip = self._client_ip(scope, headers)
            allowed, retry_after = self._anonymous.allow(f"ip:{ip}", now)
            if not allowed:
                await self._reject(scope, receive, send, retry_after)
                return
            await self.app(scope, receive, send)
            return

        if path in self.anon_paths:
            ip = self._client_ip(scope, headers)
            allowed, retry_after = self._anonymous.allow(f"ip:{ip}", now)
            if not allowed:
                await self._reject(scope, receive, send, retry_after)
                return
        await self.app(scope, receive, send)


def cors_settings_from_string(raw: str) -> list[str]:
    """解析逗号分隔的 CORS 白名单；空串/全空项返回空列表。

    ``allow_credentials=true`` 与通配 ``*`` 不兼容（浏览器会拒绝带凭证的
    通配响应），此处显式报错而非静默降级：白名单必须在配置里写清楚。
    """
    origins: list[str] = []
    for item in (raw or "").split(","):
        origin = item.strip()
        if origin and origin not in origins:
            origins.append(origin)
    if "*" in origins:
        raise ValueError(
            "FINRAG_CORS_ALLOW_ORIGINS 不允许使用 *（本服务 CORS 始终携带 "
            "allow_credentials，浏览器会拒绝通配来源）；请改为显式来源列表，"
            "或留空表示不启用 CORS。"
        )
    return origins
