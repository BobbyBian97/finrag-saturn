"""认证路由（等保三级）：登录、当前用户、修改口令、登出。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from finrag_saturn.api.deps import (
    SESSION_COOKIE_NAME,
    AuthContext,
    SecurityContext,
    get_auth_context,
    get_container,
    get_full_auth_context,
    security_context,
)
from finrag_saturn.api.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    OkResponse,
    UserOut,
    to_login_response,
    to_user_out,
)
from finrag_saturn.bootstrap import Container

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _is_secure_request(request: Request) -> bool:
    """直连 https 或可信反代声明 X-Forwarded-Proto=https 时加 Secure。

    注：该头仅影响本响应 Set-Cookie 的 Secure 属性，不参与身份/限流判定，
    故不要求 FINRAG_TRUST_PROXY；信任边界见 deps.security_context。
    """
    if request.url.scheme == "https":
        return True
    return request.headers.get("x-forwarded-proto", "").strip().lower() == "https"


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    container: Container = Depends(get_container),
    security: SecurityContext = Depends(security_context),
) -> LoginResponse:
    """用户名口令登录；失败统一 401，角色不允许登录返回 403。

    成功同时下发 ``finrag_session`` HttpOnly Cookie（SameSite=Lax；https 或
    X-Forwarded-Proto=https 时追加 Secure），令牌解析时 Authorization 优先、
    该 Cookie 兜底（T0-4）。
    """
    result = container.auth.login(
        payload.username,
        payload.password,
        ip=security.ip,
        user_agent=security.user_agent,
    )
    response.set_cookie(
        SESSION_COOKIE_NAME,
        result.token,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_secure_request(request),
    )
    return to_login_response(result)


@router.get("/me", response_model=UserOut)
def me(
    context: AuthContext = Depends(get_full_auth_context),
    container: Container = Depends(get_container),
) -> UserOut:
    """当前登录用户（需完整权限会话）。"""
    return to_user_out(container.auth.profile_for(context.user))


@router.post("/change-password", response_model=OkResponse)
def change_password(
    payload: ChangePasswordRequest,
    context: AuthContext = Depends(get_auth_context),
    container: Container = Depends(get_container),
    security: SecurityContext = Depends(security_context),
) -> OkResponse:
    """修改口令（password_change 或 full scope）；成功后吊销全部会话。"""
    container.auth.change_password(
        context.token,
        payload.old_password,
        payload.new_password,
        ip=security.ip,
        user_agent=security.user_agent,
    )
    return OkResponse()


@router.post("/logout", response_model=OkResponse)
def logout(
    response: Response,
    context: AuthContext = Depends(get_auth_context),
    container: Container = Depends(get_container),
    security: SecurityContext = Depends(security_context),
) -> OkResponse:
    """吊销当前令牌，并清除 ``finrag_session`` 登录 Cookie。"""
    container.auth.logout(
        context.token,
        context.user,
        ip=security.ip,
        user_agent=security.user_agent,
    )
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return OkResponse()
