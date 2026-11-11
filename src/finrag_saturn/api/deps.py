"""API 依赖注入：配置与当前用户（一期 X-FinRAG-User 头占位，TQ-6 后升级 SSO）。"""
from __future__ import annotations

from functools import lru_cache

from fastapi import Header

from finrag_saturn.config import Settings
from finrag_saturn.types import User


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()


def get_current_user(
    x_finrag_user: str = Header(default="anonymous", alias="X-FinRAG-User"),
) -> User:
    """一期身份传递：请求头占位；M3 接入 Authorizer 后强制校验。"""
    return User(id=x_finrag_user, username=x_finrag_user)
