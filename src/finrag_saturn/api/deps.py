"""API 依赖注入：容器、配置与当前用户（一期 X-FinRAG-User 头占位，TQ-6 后升级 SSO）。"""
from __future__ import annotations

from functools import lru_cache

from fastapi import Depends, Header, HTTPException

from finrag_saturn.bootstrap import Container, build_container
from finrag_saturn.config import Settings
from finrag_saturn.types import User


@lru_cache(maxsize=1)
def get_container() -> Container:
    return build_container()


def get_settings() -> Settings:
    return get_container().settings


def get_current_user(
    container: Container = Depends(get_container),
    x_finrag_user: str = Header(default="anonymous", alias="X-FinRAG-User"),
) -> User:
    """一期身份传递：请求头 → 本地用户表；未登记用户无任何语料权限。"""
    user = container.store.get_user_by_username(x_finrag_user)
    if user is None:
        user = User(id=x_finrag_user, username=x_finrag_user)
    if user.disabled:
        raise HTTPException(status_code=401, detail="用户已被禁用")
    return user
