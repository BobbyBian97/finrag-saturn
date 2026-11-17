"""FastAPI 应用工厂：注册全部路由与统一错误模型（FRS-RA-003 2.3/8 章）。"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from finrag_saturn import __version__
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
from finrag_saturn.config import load_app_settings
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


class UploadSizeLimitMiddleware:
    """在 multipart 解析前按 Content-Length 拒绝超限上传。

    Starlette 的 UploadFile 对 >1MiB 的分块使用 SpooledTemporaryFile（默认写入
    系统临时目录）。若超大请求先进入解析，文件可能已落盘到 C 盘；本中间件在
    body 解析前直接返回 413，确保"不写 C 盘"约束。Content-Length 缺失或非法
    （如 chunked 传输）时无法预判，放行给应用层流式计数兜底（残余风险见文档）。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope.get("method") == "POST"
            and scope.get("path", "").rstrip("/") == _UPLOAD_PATH
        ):
            app = scope.get("app")
            limit = getattr(getattr(app, "state", None), "max_upload_bytes", None)
            length = _content_length(scope)
            if isinstance(limit, int) and length is not None and length > limit:
                response = JSONResponse(
                    status_code=413,
                    content={
                        "code": "FileTooLargeError",
                        "message": f"上传文件超过大小上限 {limit} 字节",
                        "detail": "",
                    },
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(*, max_upload_bytes: int | None = None) -> FastAPI:
    """构建 FastAPI 应用；业务端点已按期次点亮（评测二期仍 501）。

    ``max_upload_bytes`` 供测试显式注入；缺省从应用配置加载，保证 uvicorn
    ``--factory`` 启动时中间件与 FilesService 使用同一上限。
    """
    if max_upload_bytes is None:
        max_upload_bytes = load_app_settings().max_upload_bytes
    app = FastAPI(
        title="FinRAG-Saturn",
        version=__version__,
        description="企业级金融 RAG 系统服务层（FRS-RA-003）",
    )
    app.state.max_upload_bytes = max_upload_bytes
    app.add_middleware(UploadSizeLimitMiddleware)
    for module in (health, auth, users, qa, sessions, documents, files, audit, eval):
        app.include_router(module.router)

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
