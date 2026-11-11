"""FastAPI 应用工厂：注册全部路由（FRS-RA-003 2.3/8 章）。"""
from __future__ import annotations

from fastapi import FastAPI

from finrag_saturn import __version__
from finrag_saturn.api.routers import audit, documents, eval, health, qa, sessions


def create_app() -> FastAPI:
    """构建 FastAPI 应用。业务端点在里程碑点亮前统一返回 501。"""
    app = FastAPI(
        title="FinRAG-Saturn",
        version=__version__,
        description="企业级金融 RAG 系统服务层（FRS-RA-003）",
    )
    for module in (health, qa, sessions, documents, audit, eval):
        app.include_router(module.router)
    return app
