"""FastAPI 应用工厂：注册全部路由与统一错误模型（FRS-RA-003 2.3/8 章）。"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from finrag_saturn import __version__
from finrag_saturn.api.monitoring import MonitoringMiddleware
from finrag_saturn.api.routers import audit, documents, eval, health, qa, sessions
from finrag_saturn.api.routers import monitor as monitor_routes
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import (
    FinragError,
    IngestError,
    NotFoundError,
    PermissionDeniedError,
    ProviderError,
    UnsupportedFormatError,
)

_ERROR_STATUS: tuple[tuple[type[FinragError], int], ...] = (
    (PermissionDeniedError, 403),
    (NotFoundError, 404),
    (UnsupportedFormatError, 400),
    (IngestError, 400),
    (ProviderError, 502),
)


def create_app() -> FastAPI:
    """构建 FastAPI 应用；业务端点已按期次点亮（评测二期仍 501）。"""
    from finrag_saturn.observability import monitor

    monitor.configure(Settings.from_env())  # 工厂路径先行生效；容器装配时再校准
    app = FastAPI(
        title="FinRAG-Saturn",
        version=__version__,
        description="企业级金融 RAG 系统服务层（FRS-RA-003）",
    )
    app.add_middleware(MonitoringMiddleware)
    for module in (health, qa, sessions, documents, audit, eval):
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
