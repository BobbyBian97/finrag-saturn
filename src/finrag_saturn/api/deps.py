"""API 依赖注入：容器、配置、Bearer 会话与当前用户。

认证边界（T0-3 prod/dev 身份矩阵）：
- 管理端业务端点（文档、索引、审计、评测、用户管理）一律使用
  ``get_management_user``/``get_full_auth_context``，只接受有效完整会话的
  ``Authorization: Bearer``；可伪造的 ``X-FinRAG-User`` 在这些端点上不再被信任
  （prod/dev 均如此）。账号跨端隔离：管理端只认三员角色，问答端账号
  （analyst/guest）持有效令牌也一律 403。
- 问答端（QA/会话）由 ``get_current_user`` 按环境解析身份：
  * 有 Bearer：必须是完整会话且角色属于问答端账号（analyst/guest）；三员令牌
    即使有效也 403（管理端账号不能用在问答端）。
  * dev：保留现状——无 Bearer 时按 ``X-FinRAG-User`` 回退（缺省 anonymous），
    保证既有 e2e 与本地联调不回归；一旦携带 Authorization，则绝不回退。
  * prod（fail-closed）：
    - 有 Bearer → 正常鉴权（无效 401 / password_change 会话 403）；
    - 无 Bearer 但携带 X-FinRAG-User → **403**（身份头仅开发环境可用）；
    - 两者皆无 → 合成匿名用户 User(id="anonymous", role="anonymous")，
      其公开级授权由 bootstrap 预置的 role grant 提供。
  * 匿名限制（仅 prod 匿名身份触发，dev 回退用户不受影响）：
    - 会话类端点（/api/v1/qa/sessions*）必须登录，匿名 → 401；
    - 匿名携带 session_id 调 /qa/ask 或 /qa/stream → 401；
    - 匿名仅可用无 session 的单轮问答。
- 令牌来源：Authorization: Bearer 优先；无 Authorization 头时回退读
  ``finrag_session`` 登录 Cookie（HttpOnly，由 POST /api/v1/auth/login 下发）。
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from finrag_saturn.bootstrap import Container, build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import AuthenticationError, PermissionDeniedError
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.services.auth_service import (
    ADMIN_LOGIN_ROLES,
    QA_LOGIN_ROLES,
    SCOPE_FULL,
)
from finrag_saturn.types import AuthSession, User

_container: Container | None = None
_container_lock = threading.Lock()

# 登录会话 Cookie 名（T0-4）：auth 路由下发/清除与 deps 兜底解析共用此常量。
SESSION_COOKIE_NAME = "finrag_session"

# prod 无凭证请求的合成匿名身份；bootstrap 预置 role=anonymous 的公开级 grant。
ANONYMOUS_ROLE = "anonymous"

# 会话归属豁免：sysadmin 可跨用户管理会话（三权分立下的运维通道）。
SESSION_OWNER_EXEMPT_ROLE = "sysadmin"


def record_auth_deny(
    container: Container,
    *,
    user_id: str,
    role: str,
    reason: str,
    path: str = "",
) -> None:
    """依赖层 403/401 也写入 AUTH_DENY（与 authorizer 口径一致）。

    依赖层此前直接抛 HTTPException，导致角色跨端、prod 身份头伪造等
    拒绝没有审计痕迹；审计写入失败不得掩盖原始拒绝。
    """
    try:
        AuditService(container.store).record(
            user_id=user_id or "unknown",
            action=AuditAction.AUTH_DENY,
            resource="auth",
            detail={"reason": reason, "role": role, "path": path},
            outcome="denied",
        )
    except Exception:  # noqa: BLE001 - 审计失败不改变拒绝语义
        logging.getLogger(__name__).exception("写入 AUTH_DENY 审计失败")


def ensure_session_owner(container: Container, session_id: str, user: User) -> None:
    """校验会话归属（F-07 IDOR 防护）：仅会话属主与 sysadmin 可操作。

    ``/api/v1/qa/sessions`` 各端点与 ``/api/v1/qa/ask``、``/qa/stream`` 的
    ``session_id`` 通道共用此校验——否则任意身份可携带他人会话 ID 经
    单轮问答入口读写他人会话历史。
    """
    session = container.sessions.get(session_id)
    if session.user_id != user.id and user.role != SESSION_OWNER_EXEMPT_ROLE:
        raise PermissionDeniedError("只能访问自己的会话")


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
            try:
                container.ingest_runner.recover()
            except Exception:  # noqa: BLE001 - 恢复失败不得阻断服务启动
                logging.getLogger(__name__).exception(
                    "启动恢复失败；服务继续启动，未恢复任务待下次重启重试"
                )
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
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> str | None:
    """解析会话令牌：Authorization: Bearer 优先，无 Authorization 时回退登录 Cookie。

    Authorization 存在但格式错误（非 Bearer/空令牌）仍直接 401（fail-closed，
    不落入 Cookie 兜底）；Cookie 仅在完全没有 Authorization 头时使用。
    """
    if authorization is not None:
        scheme, _, token = authorization.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(status_code=401, detail="认证令牌格式错误")
        return token
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME, "")
    return cookie_token.strip() or None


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
    container: Container = Depends(get_container),
) -> AuthContext:
    """仅接受完整权限会话（password_change 会话只能改密/登出）。"""
    if context.scope != SCOPE_FULL:
        record_auth_deny(
            container,
            user_id=context.user.id,
            role=context.user.role,
            reason="password_change_scope_denied",
        )
        raise HTTPException(status_code=403, detail="当前会话仅允许修改密码")
    return context


def get_management_user(
    context: AuthContext = Depends(get_full_auth_context),
    container: Container = Depends(get_container),
) -> User:
    """管理端端点当前用户：仅接受 Bearer 完整会话，拒绝请求头伪造身份。

    账号跨端隔离：仅三员（sysadmin/secadmin/auditor）可访问管理端业务端点；
    问答端账号（analyst/guest）即使持有效完整令牌也 403。
    """
    if context.user.role not in ADMIN_LOGIN_ROLES:
        record_auth_deny(
            container,
            user_id=context.user.id,
            role=context.user.role,
            reason="management_role_denied",
        )
        raise HTTPException(status_code=403, detail="该账号角色不允许访问管理端")
    return context.user


def _anonymous_user() -> User:
    return User(id=ANONYMOUS_ROLE, username=ANONYMOUS_ROLE, role=ANONYMOUS_ROLE)


async def _request_session_id(request: Request) -> str | None:
    """读取 JSON 请求体中的 session_id（仅用于匿名会话判定）。

    Starlette 会缓存已读取的请求体，路由层随后的模型解析不受影响；
    非字典体/解析失败一律视为无 session_id，交由后续校验兜底。
    """
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001 - 空体/非 JSON/非法 JSON 不属于身份判定失败
        return None
    if not isinstance(payload, dict):
        return None
    value = payload.get("session_id")
    return value if isinstance(value, str) and value else None


def _require_login_for_anonymous(path: str) -> bool:
    """该问答端路径是否属于会话类操作（匿名一律 401）。"""
    if path.startswith("/api/v1/qa/sessions"):
        return True
    # /qa/ask、/qa/stream 的会话化形态（携带 session_id）在调用处另行判定。
    return path in ("/api/v1/qa/ask", "/api/v1/qa/stream")


async def get_current_user(
    request: Request,
    container: Container = Depends(get_container),
    token: str | None = Depends(get_bearer_token),
    x_finrag_user: str | None = Header(default=None, alias="X-FinRAG-User"),
) -> User:
    """问答端当前用户：按环境套用 T0-3 身份矩阵（见模块 docstring）。

    仅供 QA/会话路由使用；管理端端点必须改用 ``get_management_user``。
    Bearer（或登录 Cookie）优先且绝不回退请求头；无凭证身份按环境分流：
    dev 回退 X-FinRAG-User（缺省 anonymous），prod fail-closed。
    """
    if token is not None:
        try:
            user, session = container.auth.authenticate(token)
        except AuthenticationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        if session.scope != SCOPE_FULL:
            raise HTTPException(status_code=403, detail="当前会话仅允许修改密码")
        if user.role not in QA_LOGIN_ROLES:
            # 账号跨端隔离：三员令牌即使有效也不得用于问答端（反向见
            # get_management_user）；dev 身份头回退不受影响（无令牌）。
            await run_in_threadpool(
                record_auth_deny,
                container,
                user_id=user.id,
                role=user.role,
                reason="qa_role_denied",
                path=request.url.path,
            )
            raise HTTPException(status_code=403, detail="该账号角色不允许访问问答端")
        return user

    if container.settings.env == "prod":
        if x_finrag_user is not None:
            # 身份头仅开发环境可用；prod 携带即拒绝（fail-closed）。
            await run_in_threadpool(
                record_auth_deny,
                container,
                user_id=ANONYMOUS_ROLE,
                role=ANONYMOUS_ROLE,
                reason="prod_identity_header_denied",
                path=request.url.path,
            )
            raise HTTPException(
                status_code=403, detail="身份请求头仅开发环境可用，请登录后访问"
            )
        path = request.url.path
        if path.startswith("/api/v1/qa/sessions"):
            # 会话类端点必须登录：匿名访问一律 401。
            raise HTTPException(
                status_code=401, detail="会话操作需要登录，请先登录后再试"
            )
        if _require_login_for_anonymous(path) and (
            await _request_session_id(request) is not None
        ):
            # 匿名携带 session_id 调 /qa/ask、/qa/stream → 401；
            # 无 session_id 时放行为匿名单轮问答。
            raise HTTPException(
                status_code=401, detail="会话问答需要登录，请先登录后再试"
            )
        return _anonymous_user()

    # dev 回退：无凭证时按 X-FinRAG-User 认定（未携带则视为 anonymous）。
    username = x_finrag_user if x_finrag_user is not None else "anonymous"
    user = container.store.get_user_by_username(username)
    if user is None:
        user = User(id=username, username=username)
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
