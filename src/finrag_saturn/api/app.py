"""FastAPI 应用工厂：注册全部路由与统一错误模型（FRS-RA-003 2.3/8 章）。"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from finrag_saturn import __version__
from finrag_saturn.api import deps
from finrag_saturn.api.monitoring import MonitoringMiddleware
from finrag_saturn.api.routers import (
    audit,
    auth,
    documents,
    eval,
    files,
    health,
    qa,
    sessions,
    users,
)
from finrag_saturn.api.routers import monitor as monitor_routes
from finrag_saturn.api.security_middleware import (
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    cors_settings_from_string,
)
from finrag_saturn.config import Settings, load_app_settings
from finrag_saturn.core.exceptions import (
    AuthenticationError,
    ConflictError,
    FileTooLargeError,
    FinragError,
    IngestError,
    NotFoundError,
    PermissionDeniedError,
    ProviderError,
    UnsupportedFormatError,
    ValidationError,
)

_ERROR_STATUS: tuple[tuple[type[FinragError], int], ...] = (
    (AuthenticationError, 401),
    (PermissionDeniedError, 403),
    (NotFoundError, 404),
    (FileTooLargeError, 413),
    (ValidationError, 400),
    (UnsupportedFormatError, 400),
    (IngestError, 400),
    (ConflictError, 409),
    (ProviderError, 502),
)

_UPLOAD_PATH = "/api/v1/files"


def _content_length(scope: Scope) -> int | None:
    """从 ASGI headers 读取 Content-Length；缺失或非法返回 None（交由应用层流式兜底）。"""
    for name, value in scope.get("headers", []):
        if name.lower() != b"content-length":
            continue
        try:
            length = int(value)
        except ValueError:
            return None
        return length if length >= 0 else None
    return None


_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


class RequestBodyTooLargeError(BaseException):
    """流式读取时发现请求体超限（Content-Length 缺失/分块传输）。

    必须继承 ``BaseException``：FastAPI 的 body 解析会把 ``Exception`` 统一
    吞成 400 "There was an error parsing the body"，从而掩盖 413。基类信号
    穿透框架，由本中间件捕获后返回统一 413。
    """

    def __init__(self, limit: int, *, upload: bool) -> None:
        super().__init__(f"请求体超过大小上限 {limit} 字节")
        self.limit = limit
        self.upload = upload


class RequestBodyLimitMiddleware:
    """在 body 解析/认证前限制请求体大小（含 chunked 传输）。

    上传路径（``/api/v1/files``）用 ``max_upload_bytes``，其余写请求用更严格的
    ``max_request_bytes``。Content-Length 可预判时直接 413；缺失或分块传输时
    包装 ``receive`` 逐块计数，超限即中止读取并返回 413，避免 Starlette 把
    未认证的 multipart 落到 ``SpooledTemporaryFile`` 或把大 JSON 读入内存。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    @staticmethod
    async def _reject(
        scope: Scope, receive: Receive, send: Send, limit: int, *, upload: bool
    ) -> None:
        code = "FileTooLargeError" if upload else "RequestTooLargeError"
        message = (
            f"上传文件超过大小上限 {limit} 字节"
            if upload
            else f"请求体超过大小上限 {limit} 字节"
        )
        response = JSONResponse(
            status_code=413,
            content={"code": code, "message": message, "detail": ""},
        )
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return
        app = scope.get("app")
        state = getattr(app, "state", None)
        upload = scope.get("path", "").rstrip("/") == _UPLOAD_PATH
        limit = getattr(
            state, "max_upload_bytes" if upload else "max_request_bytes", None
        )
        if not isinstance(limit, int) or limit <= 0:
            await self.app(scope, receive, send)
            return

        length = _content_length(scope)
        if length is not None and length > limit:
            await self._reject(scope, receive, send, limit, upload=upload)
            return

        received = 0
        response_started = False

        async def limited_receive() -> dict:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise RequestBodyTooLargeError(limit, upload=upload)
            return message

        async def send_wrapper(message: dict) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, send_wrapper)
        except RequestBodyTooLargeError as exc:
            if response_started:
                raise
            await self._reject(
                scope, receive, send, exc.limit, upload=exc.upload
            )


def _middleware_container(scope: Scope):
    """限流中间件取容器：优先测试注入（dependency_overrides），再走进程单例。"""
    app = scope.get("app")
    overrides = getattr(app, "dependency_overrides", None) or {}
    override = overrides.get(deps.get_container)
    if override is not None:
        return override()
    return deps.get_container()


def create_app(
    *,
    max_upload_bytes: int | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    """构建 FastAPI 应用；业务端点已按期次点亮（F-12 评测已提供最小闭环）。

    ``max_upload_bytes`` 供测试显式注入；缺省从应用配置加载，保证 uvicorn
    ``--factory`` 启动时中间件与 FilesService 使用同一上限。``settings``
    同理：缺省从应用配置加载一次，供安全中间件组（T0-4）使用。

    prod（FINRAG_ENV=prod）差异：/docs、/redoc、/openapi.json 不注册
    （访问即 404）；dev 保持 FastAPI 默认文档路由不变。
    """
    if settings is None:
        settings = load_app_settings()
    if max_upload_bytes is None:
        max_upload_bytes = settings.max_upload_bytes
    is_prod = settings.env == "prod"
    from finrag_saturn.observability import monitor

    # 工厂路径先行生效（uvicorn --factory 无请求也会构建应用）；容器装配时再校准。
    monitor.configure(settings)
    app = FastAPI(
        title="FinRAG-Saturn",
        version=__version__,
        description="企业级金融 RAG 系统服务层（FRS-RA-003）",
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
    )
    app.state.max_upload_bytes = max_upload_bytes
    app.state.max_request_bytes = settings.max_request_bytes
    app.state.finrag_settings = settings
    # 中间件栈（后添加者在最外层）：Monitoring 最外，413/429/CORS/安全头等
    # 短路响应也计入请求指标；监控关闭时直接透传，无额外开销。
    app.add_middleware(RequestBodyLimitMiddleware)
    app.add_middleware(
        RateLimitMiddleware,
        auth_cpm=settings.rate_limit_auth_cpm,
        anon_qpm=settings.rate_limit_anonymous_qpm,
        login_per_min=settings.rate_limit_login_per_min,
        anon_paths=("/api/v1/qa/ask", "/api/v1/qa/stream"),
        identity_header_enabled=settings.env != "prod",
        # /metrics 供 Prometheus 回环采集：与 /healthz 同样免限流（无鉴权只读）。
        exempt_paths=("/healthz", "/metrics"),
        trust_proxy=settings.trust_proxy,
        container_provider=_middleware_container,
    )
    # CORS 白名单为空 = 不下发 CORS 头（默认同源部署，无跨域需求）。
    allow_origins = cors_settings_from_string(settings.cors_allow_origins)
    if allow_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=allow_origins,
            allow_credentials=True,
            allow_methods=("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"),
            allow_headers=("Authorization", "Content-Type", "X-FinRAG-User"),
            max_age=600,
        )
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(MonitoringMiddleware)
    for module in (health, auth, users, qa, sessions, documents, files, audit, eval):
        app.include_router(module.router)
    app.include_router(monitor_routes.router)
    app.include_router(monitor_routes.metrics_router)

    @app.exception_handler(FinragError)
    async def _finrag_error_handler(request: Request, exc: FinragError) -> JSONResponse:
        status_code = 500
        for exc_type, code in _ERROR_STATUS:
            if isinstance(exc, exc_type):
                status_code = code
                break
        return JSONResponse(
            status_code=status_code,
            content={
                "code": type(exc).__name__,
                "message": str(exc),
                "detail": "",
            },
        )

    return app
