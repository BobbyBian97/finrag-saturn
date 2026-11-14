"""FastAPI 应用工厂：注册全部路由与统一错误模型（FRS-RA-003 2.3/8 章）。"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from finrag_saturn import __version__
from finrag_saturn.api.routers import (
    audit,
    auth,
    documents,
    eval,
    health,
    qa,
    sessions,
    users,
)
from finrag_saturn.core.exceptions import (
    AuthenticationError,
    ConflictError,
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
    (ValidationError, 400),
    (UnsupportedFormatError, 400),
    (IngestError, 400),
    (ConflictError, 409),
    (ProviderError, 502),
)


def create_app() -> FastAPI:
    """构建 FastAPI 应用；业务端点已按期次点亮（评测二期仍 501）。"""
    app = FastAPI(
        title="FinRAG-Saturn",
        version=__version__,
        description="企业级金融 RAG 系统服务层（FRS-RA-003）",
    )
    for module in (health, auth, users, qa, sessions, documents, audit, eval):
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
