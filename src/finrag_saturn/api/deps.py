"""API 依赖注入：容器、配置、Bearer 会话与当前用户。

认证边界：
- 管理端业务端点（文档、索引、审计、评测、用户管理）一律使用
  ``get_management_user``/``get_full_auth_context``，只接受有效完整会话的
  ``Authorization: Bearer``；可伪造的 ``X-FinRAG-User`` 在这些端点上不再被信任。
- 问答端（QA/会话）在 TQ-6 统一身份前保留旧请求头回退，由
  ``get_current_user`` 提供；一旦携带 Authorization，则绝不回退。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request

from finrag_saturn.bootstrap import Container, build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import AuthenticationError
from finrag_saturn.services.auth_service import SCOPE_FULL
from finrag_saturn.types import AuthSession, User

_container: Container | None = None
_container_lock = threading.Lock()


def get_container() -> Container:
    """进程级容器单例（双检锁）：冷启动并发请求只构建一次、恢复一次。

    真实服务启动后恢复未完成接入：pending 重新入队，中断状态置 failed。
    测试通过 dependency_overrides 注入容器，不会触发这里的恢复逻辑；需要验证
    构建行为时可 monkeypatch 本模块的 ``build_container`` 并重置 ``_container``。
    """
    global _container
    container = _container
    if container is not None:
        return container
    with _container_lock:
        container = _container
        if container is None:
            container = build_container()
            container.ingest_runner.recover()
            _container = container
    return container


def get_settings(container: Container = Depends(get_container)) -> Settings:
    return container.settings


@dataclass(frozen=True)
class SecurityContext:
    """认证/管理事件留痕所需的调用方信息。"""

    ip: str
    user_agent: str


@dataclass(frozen=True)
class AuthContext:
    user: User
    session: AuthSession
    token: str

    @property
    def scope(self) -> str:
        return self.session.scope


def get_bearer_token(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> str | None:
    """解析 Bearer 令牌；无 Authorization 返回 None，格式错误直接 401。"""
    if authorization is None:
        return None
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="认证令牌格式错误")
    return token


def get_auth_context(
    token: str | None = Depends(get_bearer_token),
    container: Container = Depends(get_container),
) -> AuthContext:
    """必须携带有效 Bearer 令牌（任意 scope）。"""
    if token is None:
        raise HTTPException(status_code=401, detail="缺少认证令牌")
    try:
        user, session = container.auth.authenticate(token)
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return AuthContext(user=user, session=session, token=token)


def get_full_auth_context(
    context: AuthContext = Depends(get_auth_context),
) -> AuthContext:
    """仅接受完整权限会话（password_change 会话只能改密/登出）。"""
    if context.scope != SCOPE_FULL:
        raise HTTPException(status_code=403, detail="当前会话仅允许修改密码")
    return context


def get_management_user(context: AuthContext = Depends(get_full_auth_context)) -> User:
    """管理端端点当前用户：仅接受 Bearer 完整会话，拒绝请求头伪造身份。"""
    return context.user


def get_current_user(
    container: Container = Depends(get_container),
    token: str | None = Depends(get_bearer_token),
    x_finrag_user: str = Header(default="anonymous", alias="X-FinRAG-User"),
) -> User:
    """问答端当前用户：Bearer 优先且不回退；无 Authorization 时兼容旧头。

    仅供 QA/会话路由使用；管理端端点必须改用 ``get_management_user``。
    """
    if token is not None:
        try:
            user, session = container.auth.authenticate(token)
        except AuthenticationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        if session.scope != SCOPE_FULL:
            raise HTTPException(status_code=403, detail="当前会话仅允许修改密码")
        return user

    user = container.store.get_user_by_username(x_finrag_user)
    if user is None:
        user = User(id=x_finrag_user, username=x_finrag_user)
    if user.disabled:
        raise HTTPException(status_code=401, detail="用户已被禁用")
    return user


def security_context(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> SecurityContext:
    """提取审计所需 IP/UA；仅 FINRAG_TRUST_PROXY=true 时信任 X-Forwarded-For。

    取最右一跳（可信反向代理追加的真实来源）；左侧值可由客户端任意伪造，
    一律忽略。
    """
    ip = request.client.host if request.client is not None else ""
    if settings.trust_proxy:
        forwarded = request.headers.get("x-forwarded-for", "")
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if hops:
            ip = hops[-1]
    return SecurityContext(
        ip=ip, user_agent=request.headers.get("user-agent", "")
    )
