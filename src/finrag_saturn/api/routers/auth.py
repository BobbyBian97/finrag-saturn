"""认证路由（等保三级）：登录、当前用户、修改口令、登出、TOTP 双因素。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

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
    TotpDisableRequest,
    TotpEnrollResponse,
    TotpStatusResponse,
    TotpVerifyRequest,
    UserOut,
    to_login_response,
    to_user_out,
)
from finrag_saturn.bootstrap import Container
from finrag_saturn.core.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    TotpInvalidError,
    TotpRequiredError,
)
from finrag_saturn.services.auth_service import (
    TOTP_INVALID_MESSAGE,
    TOTP_REQUIRED_MESSAGE,
    TOTP_ROLES,
)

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

    T3 TOTP（仅 FINRAG_TOTP_ENABLE=true 且账号已启用时生效）：
    - 缺码 → 401 ``code=totp_required``（客户端据此进入二次输入）；
    - 错码/重放 → 401 ``code=invalid_totp``；
    - 两者均发生在口令校验通过之后；口令错误时保持原有统一 401 语义，
      不泄露账号存在性。开关关闭时行为与现状完全一致。
    """
    try:
        result = container.auth.login(
            payload.username,
            payload.password,
            ip=security.ip,
            user_agent=security.user_agent,
            totp_code=payload.totp_code,
            client=payload.client,
        )
    except TotpRequiredError:
        return JSONResponse(
            status_code=401,
            content={
                "code": "totp_required",
                "message": TOTP_REQUIRED_MESSAGE,
                "detail": "",
            },
        )
    except TotpInvalidError:
        return JSONResponse(
            status_code=401,
            content={
                "code": "invalid_totp",
                "message": TOTP_INVALID_MESSAGE,
                "detail": "",
            },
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


# ---- TOTP 双因素（T3；仅 sysadmin/secadmin，默认关闭）--------------------


def _totp_gate(container: Container, context: AuthContext) -> None:
    """管理端 TOTP 端点公共前置（服务层 _totp_manage_gate 同款语义）。

    - 开关关闭 → 404（不暴露功能面，行为与现状一致）；
    - 非 sysadmin/secadmin → 403。
    """
    if not container.settings.totp_enable:
        raise NotFoundError("TOTP 双因素认证未启用")
    if context.user.role not in TOTP_ROLES:
        raise PermissionDeniedError("仅系统管理员/安全管理员可管理 TOTP")


@router.get("/totp/status", response_model=TotpStatusResponse)
def totp_status(
    context: AuthContext = Depends(get_full_auth_context),
    container: Container = Depends(get_container),
) -> TotpStatusResponse:
    """当前账号 TOTP 绑定状态（不含 secret）。"""
    _totp_gate(container, context)
    status = container.auth.totp_status(context.user)
    return TotpStatusResponse(
        enabled=status.enabled,
        pending=status.pending,
        confirmed_at=status.confirmed_at,
        issuer=status.issuer,
    )


@router.post("/totp/enroll", response_model=TotpEnrollResponse)
def totp_enroll(
    context: AuthContext = Depends(get_full_auth_context),
    container: Container = Depends(get_container),
    security: SecurityContext = Depends(security_context),
) -> TotpEnrollResponse:
    """生成绑定密钥（enabled=false，需 verify 后启用）。

    未启用可重复 enroll 覆盖旧密钥；已启用需先 disable。响应携带
    secret 与 otpauth:// 绑定串：仅本次下发，客户端须立即导入验证器，
    服务端不回显、日志不记录。
    """
    _totp_gate(container, context)
    secret, url = container.auth.totp_enroll(
        context.user, ip=security.ip, user_agent=security.user_agent
    )
    return TotpEnrollResponse(secret=secret, otpauth_url=url)


@router.post("/totp/verify", response_model=OkResponse)
def totp_verify(
    payload: TotpVerifyRequest,
    context: AuthContext = Depends(get_full_auth_context),
    container: Container = Depends(get_container),
    security: SecurityContext = Depends(security_context),
) -> OkResponse:
    """校验 6 位码 → enabled=true 并记录 confirmed_at；失败 401。"""
    _totp_gate(container, context)
    container.auth.totp_verify(
        context.user,
        payload.code,
        ip=security.ip,
        user_agent=security.user_agent,
        session_token=context.token,
    )
    return OkResponse()


@router.post("/totp/disable", response_model=OkResponse)
def totp_disable(
    payload: TotpDisableRequest,
    context: AuthContext = Depends(get_full_auth_context),
    container: Container = Depends(get_container),
    security: SecurityContext = Depends(security_context),
) -> OkResponse:
    """需有效动态码 → 清空 secret 并置 enabled=false。"""
    _totp_gate(container, context)
    container.auth.totp_disable(
        context.user,
        payload.code,
        ip=security.ip,
        user_agent=security.user_agent,
    )
    return OkResponse()
