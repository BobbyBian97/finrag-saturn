"""用户管理路由（仅安全管理员 secadmin）：三权分立的服务端强制点。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from finrag_saturn.api.deps import (
    AuthContext,
    SecurityContext,
    get_container,
    get_full_auth_context,
    record_auth_deny,
    security_context,
)
from finrag_saturn.api.schemas import (
    UserCreateRequest,
    UserCreateResponse,
    UserOut,
    UserResetResponse,
    UserUpdateRequest,
    to_user_out,
)
from finrag_saturn.bootstrap import Container
from finrag_saturn.core.security.authz import RoleBasedAuthorizer

router = APIRouter(prefix="/api/v1/users", tags=["users"])


def require_secadmin(
    context: AuthContext = Depends(get_full_auth_context),
    container: Container = Depends(get_container),
) -> AuthContext:
    if context.user.role != RoleBasedAuthorizer.SECADMIN_ROLE:
        record_auth_deny(
            container,
            user_id=context.user.id,
            role=context.user.role,
            reason="secadmin_required",
        )
        raise HTTPException(status_code=403, detail="仅安全管理员可执行用户管理")
    return context


@router.get("", response_model=list[UserOut])
def list_users(
    context: AuthContext = Depends(require_secadmin),
    container: Container = Depends(get_container),
) -> list[UserOut]:
    return [to_user_out(profile) for profile in container.users.list_users()]


@router.post("", response_model=UserCreateResponse)
def create_user(
    payload: UserCreateRequest,
    context: AuthContext = Depends(require_secadmin),
    container: Container = Depends(get_container),
    security: SecurityContext = Depends(security_context),
) -> UserCreateResponse:
    result = container.users.create_user(
        payload.username,
        role=payload.role,
        dept=payload.dept,
        actor=context.user,
        ip=security.ip,
        user_agent=security.user_agent,
    )
    return UserCreateResponse(
        user=to_user_out(result.profile),
        temporary_password=result.temporary_password,
    )


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: str,
    payload: UserUpdateRequest,
    context: AuthContext = Depends(require_secadmin),
    container: Container = Depends(get_container),
    security: SecurityContext = Depends(security_context),
) -> UserOut:
    profile = container.users.update_user(
        user_id,
        actor=context.user,
        dept=payload.dept,
        role=payload.role,
        disabled=payload.disabled,
        ip=security.ip,
        user_agent=security.user_agent,
    )
    return to_user_out(profile)


@router.post("/{user_id}/reset-password", response_model=UserResetResponse)
def reset_password(
    user_id: str,
    context: AuthContext = Depends(require_secadmin),
    container: Container = Depends(get_container),
    security: SecurityContext = Depends(security_context),
) -> UserResetResponse:
    result = container.users.reset_password(
        user_id,
        actor=context.user,
        ip=security.ip,
        user_agent=security.user_agent,
    )
    return UserResetResponse(
        user=to_user_out(result.profile),
        temporary_password=result.temporary_password,
    )


@router.post("/{user_id}/unlock", response_model=UserOut)
def unlock_user(
    user_id: str,
    context: AuthContext = Depends(require_secadmin),
    container: Container = Depends(get_container),
    security: SecurityContext = Depends(security_context),
) -> UserOut:
    profile = container.users.unlock(
        user_id,
        actor=context.user,
        ip=security.ip,
        user_agent=security.user_agent,
    )
    return to_user_out(profile)
