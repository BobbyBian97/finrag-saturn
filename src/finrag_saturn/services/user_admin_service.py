"""用户管理用例（安全管理员）：创建/改角色/禁用/重置口令/解锁。

三权分立保护：不能操作自身；不能创建、提升或重置系统管理员账号（防止安全
管理员借口令重置取得业务权限，系统管理员账号只能由运维 CLI 引导）；不能禁用
或降级最后一个启用状态的安全管理员；禁用/重置/改密即时吊销目标全部会话；
全部动作写审计（含 IP/UA）。
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass

from finrag_saturn.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from finrag_saturn.core.protocols import AuditLogger, AuthStore
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.core.security.password_policy import (
    generate_temporary_password,
    validate_password,
)
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.services.auth_service import AuthService, UserProfile
from finrag_saturn.types import User

# 管理端三员 + 问答端普通用户/游客（后者只能登录问答端，无管理页面）。
MANAGED_ROLES = ("sysadmin", "secadmin", "auditor", "analyst", "guest")
SECADMIN_ROLE = "secadmin"
SYSADMIN_ROLE = "sysadmin"
# 安全管理员只能自助管理业务账号；特权角色（sysadmin/secadmin/auditor）
# 只能经运维 CLI（trusted）创建/改密/禁用，防止 secadmin 自建 auditor 后
# 登录读取审计、或自建 analyst 后读取语料，绕过三权分立。
SECADMIN_MANAGED_ROLES = frozenset({"analyst", "guest"})


@dataclass
class TemporaryPasswordResult:
    profile: UserProfile
    temporary_password: str


class UserAdminService:
    def __init__(
        self,
        store: AuthStore,
        *,
        auth: AuthService | None = None,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.store = store
        self.auth = auth or AuthService(store, audit_logger=audit_logger)
        self._audit = AuditService(audit_logger) if audit_logger is not None else None
        self._write_lock = threading.Lock()  # 串行化保护规则检查与写入（防并发绕过）

    # ---- 查询 ----

    def list_users(self) -> list[UserProfile]:
        users = sorted(self.store.list_users(), key=lambda item: item.username)
        return [self.auth.profile_for(user) for user in users]

    def _get_user(self, user_id: str) -> User:
        user = self.store.get_user_by_id(user_id)
        if user is None:
            raise NotFoundError(f"用户不存在：{user_id}")
        return user

    def _get_user_by_username(self, username: str) -> User:
        user = self.store.get_user_by_username(username)
        if user is None:
            raise NotFoundError(f"用户不存在：{username}")
        return user

    def _ensure_role_manageable(
        self,
        actor: User,
        role: str,
        action: str,
        target: str,
        *,
        trusted: bool,
        ip: str,
        user_agent: str,
    ) -> None:
        """secadmin 只能管理业务账号；特权角色须走运维 CLI（trusted）。"""
        if trusted or actor.role != SECADMIN_ROLE:
            return
        if role in SECADMIN_MANAGED_ROLES:
            return
        self._audit_denied(
            actor,
            action,
            target,
            "privileged_role_denied",
            ip=ip,
            user_agent=user_agent,
        )
        raise PermissionDeniedError(
            "安全管理员只能创建/管理业务账号（analyst/guest）；"
            f"{role} 账号请由运维通过 CLI 管理"
        )

    # ---- 创建 ----

    def create_user(
        self,
        username: str,
        *,
        role: str,
        dept: str = "",
        actor: User,
        ip: str = "",
        user_agent: str = "",
        allow_sysadmin: bool = False,
    ) -> TemporaryPasswordResult:
        clean = (username or "").strip()
        self._validate_username(clean)
        self._validate_role(role)
        if self.store.get_user_by_username(clean) is not None:
            raise ConflictError(f"用户名已存在：{clean}")
        if role == SYSADMIN_ROLE and not allow_sysadmin:
            self._audit_denied(
                actor,
                AuditAction.USER_CREATE,
                clean,
                "create_sysadmin_denied",
                ip=ip,
                user_agent=user_agent,
            )
            raise PermissionDeniedError(
                "安全管理员不能创建系统管理员账号，请由运维通过 CLI 创建"
            )
        self._ensure_role_manageable(
            actor,
            role,
            AuditAction.USER_CREATE,
            clean,
            trusted=allow_sysadmin,
            ip=ip,
            user_agent=user_agent,
        )
        temporary_password = self._generate_password(clean)
        user = User(
            id=uuid.uuid4().hex,
            username=clean,
            dept=(dept or "").strip(),
            role=role,
        )
        self.store.save_user(user)
        self.store.set_password(
            user.id, hash_password(temporary_password), must_change_password=True
        )
        self._record(
            user_id=actor.id,
            action=AuditAction.USER_CREATE,
            resource=user.username,
            detail={
                "target_user_id": user.id,
                "username": user.username,
                "role": user.role,
                "dept": user.dept,
                "ip": ip,
                "user_agent": user_agent,
            },
        )
        return TemporaryPasswordResult(
            profile=self.auth.profile_for(user),
            temporary_password=temporary_password,
        )

    # ---- 更新 ----

    def update_user(
        self,
        user_id: str,
        *,
        actor: User,
        dept: str | None = None,
        role: str | None = None,
        disabled: bool | None = None,
        ip: str = "",
        user_agent: str = "",
        allow_sysadmin: bool = False,
    ) -> UserProfile:
        """串行化执行保护规则检查与写入，避免并发请求同时绕过最后管理员约束。"""
        with self._write_lock:
            return self._update_user(
                user_id,
                actor=actor,
                dept=dept,
                role=role,
                disabled=disabled,
                ip=ip,
                user_agent=user_agent,
                allow_sysadmin=allow_sysadmin,
            )

    def _update_user(
        self,
        user_id: str,
        *,
        actor: User,
        dept: str | None,
        role: str | None,
        disabled: bool | None,
        ip: str,
        user_agent: str,
        allow_sysadmin: bool,
    ) -> UserProfile:
        target = self._get_user(user_id)
        if target.id == actor.id:
            self._audit_denied(
                actor,
                AuditAction.USER_UPDATE,
                target.username,
                "self_update_denied",
                ip=ip,
                user_agent=user_agent,
            )
            raise PermissionDeniedError("不能修改或禁用当前登录账号")
        self._ensure_role_manageable(
            actor,
            target.role,
            AuditAction.USER_UPDATE,
            target.username,
            trusted=allow_sysadmin,
            ip=ip,
            user_agent=user_agent,
        )
        if role is not None:
            self._validate_role(role)
            if (
                role == SYSADMIN_ROLE
                and target.role != SYSADMIN_ROLE
                and not allow_sysadmin
            ):
                self._audit_denied(
                    actor,
                    AuditAction.USER_UPDATE,
                    target.username,
                    "promote_sysadmin_denied",
                    ip=ip,
                    user_agent=user_agent,
                )
                raise PermissionDeniedError(
                    "安全管理员不能把账号提升为系统管理员，请由运维通过 CLI 处理"
                )
            self._ensure_role_manageable(
                actor,
                role,
                AuditAction.USER_UPDATE,
                target.username,
                trusted=allow_sysadmin,
                ip=ip,
                user_agent=user_agent,
            )
        if target.role == SYSADMIN_ROLE and not target.disabled:
            loses_sysadmin = (role is not None and role != SYSADMIN_ROLE) or (
                disabled is True
            )
            if loses_sysadmin:
                other_active = any(
                    user.id != target.id
                    and user.role == SYSADMIN_ROLE
                    and not user.disabled
                    for user in self.store.list_users()
                )
                if not other_active:
                    self._audit_denied(
                        actor,
                        AuditAction.USER_UPDATE,
                        target.username,
                        "last_sysadmin_protected",
                        ip=ip,
                        user_agent=user_agent,
                    )
                    raise PermissionDeniedError(
                        "不能禁用或降级最后一个启用状态的系统管理员"
                    )
        if target.role == SECADMIN_ROLE and not target.disabled:
            loses_secadmin = (role is not None and role != SECADMIN_ROLE) or disabled is True
            if loses_secadmin:
                other_active = any(
                    user.id != target.id
                    and user.role == SECADMIN_ROLE
                    and not user.disabled
                    for user in self.store.list_users()
                )
                if not other_active:
                    self._audit_denied(
                        actor,
                        AuditAction.USER_UPDATE,
                        target.username,
                        "last_secadmin_protected",
                        ip=ip,
                        user_agent=user_agent,
                    )
                    raise PermissionDeniedError(
                        "不能禁用或降级最后一个启用状态的安全管理员"
                    )

        changes: dict[str, object] = {}
        if dept is not None and dept.strip() != target.dept:
            changes["dept"] = dept.strip()
        if role is not None and role != target.role:
            changes["role"] = role
        if disabled is not None and bool(disabled) != target.disabled:
            changes["disabled"] = bool(disabled)
        if not changes:
            return self.auth.profile_for(target)

        updated = User(
            id=target.id,
            username=target.username,
            dept=str(changes.get("dept", target.dept)),
            role=str(changes.get("role", target.role)),
            disabled=bool(changes.get("disabled", target.disabled)),
        )
        self.store.save_user(updated)
        if updated.disabled:
            self.store.prune_user_auth_sessions(updated.id, keep=0)
        self._record(
            user_id=actor.id,
            action=AuditAction.USER_UPDATE,
            resource=updated.username,
            detail={
                "target_user_id": updated.id,
                "username": updated.username,
                "changes": changes,
                "ip": ip,
                "user_agent": user_agent,
            },
        )
        return self.auth.profile_for(updated)

    # ---- 口令重置 / 解锁 ----

    def reset_password(
        self,
        user_id: str,
        *,
        actor: User,
        ip: str = "",
        user_agent: str = "",
        allow_sysadmin: bool = False,
    ) -> TemporaryPasswordResult:
        target = self._get_user(user_id)
        if target.id == actor.id:
            self._audit_denied(
                actor,
                AuditAction.PASSWORD_RESET,
                target.username,
                "self_reset_denied",
                ip=ip,
                user_agent=user_agent,
            )
            raise PermissionDeniedError("不能修改当前登录账号的密码，请使用修改密码功能")
        if target.role == SYSADMIN_ROLE and not allow_sysadmin:
            self._audit_denied(
                actor,
                AuditAction.PASSWORD_RESET,
                target.username,
                "reset_sysadmin_denied",
                ip=ip,
                user_agent=user_agent,
            )
            raise PermissionDeniedError(
                "安全管理员不能重置系统管理员口令，请由运维通过 CLI 处理"
            )
        self._ensure_role_manageable(
            actor,
            target.role,
            AuditAction.PASSWORD_RESET,
            target.username,
            trusted=allow_sysadmin,
            ip=ip,
            user_agent=user_agent,
        )
        temporary_password = self._generate_password(target.username)
        self._apply_password(
            target,
            temporary_password,
            actor=actor,
            action=AuditAction.PASSWORD_RESET,
            ip=ip,
            user_agent=user_agent,
        )
        return TemporaryPasswordResult(
            profile=self.auth.profile_for(target),
            temporary_password=temporary_password,
        )

    def set_password_by_admin(
        self,
        user_id: str,
        password: str,
        *,
        actor: User,
        ip: str = "",
        user_agent: str = "",
        allow_sysadmin: bool = False,
    ) -> UserProfile:
        """CLI 直接设定口令（需满足策略，首登仍强制改密）。"""
        target = self._get_user(user_id)
        if target.role == SYSADMIN_ROLE and not allow_sysadmin:
            self._audit_denied(
                actor,
                AuditAction.PASSWORD_RESET,
                target.username,
                "reset_sysadmin_denied",
                ip=ip,
                user_agent=user_agent,
            )
            raise PermissionDeniedError("不能重置系统管理员口令，请由运维处理")
        self._ensure_role_manageable(
            actor,
            target.role,
            AuditAction.PASSWORD_RESET,
            target.username,
            trusted=allow_sysadmin,
            ip=ip,
            user_agent=user_agent,
        )
        errors = validate_password(password, target.username)
        if errors:
            raise ValidationError("；".join(errors))
        self._apply_password(
            target,
            password,
            actor=actor,
            action=AuditAction.PASSWORD_RESET,
            ip=ip,
            user_agent=user_agent,
        )
        return self.auth.profile_for(target)

    def _apply_password(
        self,
        target: User,
        password: str,
        *,
        actor: User,
        action: str,
        ip: str,
        user_agent: str,
    ) -> None:
        security = self.store.get_user_security(target.id) or {}
        old_hash = str(security.get("password_hash") or "")
        self.store.set_password(
            target.id, hash_password(password), must_change_password=True
        )
        if old_hash:
            self.store.add_password_history(target.id, old_hash)
        self.store.prune_user_auth_sessions(target.id, keep=0)
        self._record(
            user_id=actor.id,
            action=action,
            resource=target.username,
            detail={
                "target_user_id": target.id,
                "username": target.username,
                "ip": ip,
                "user_agent": user_agent,
            },
        )

    def reset_totp(
        self,
        user_id: str,
        *,
        actor: User,
        ip: str = "",
        user_agent: str = "",
    ) -> UserProfile:
        """运维 CLI：清除目标账号 TOTP 绑定并吊销全部会话。

        用于验证器丢失/更换手机等无法自助验证的场景；不提供管理端 API
        （secadmin 不得重置其他特权账号的 MFA）。
        """
        target = self._get_user(user_id)
        self.store.disable_user_totp(target.id)
        self.store.prune_user_auth_sessions(target.id, keep=0)
        self._record(
            user_id=actor.id,
            action=AuditAction.TOTP_DISABLE,
            resource="auth",
            detail={
                "target_user_id": target.id,
                "username": target.username,
                "via": "cli",
                "ip": ip,
                "user_agent": user_agent,
            },
        )
        return self.auth.profile_for(target)

    def unlock(
        self,
        user_id: str,
        *,
        actor: User,
        ip: str = "",
        user_agent: str = "",
    ) -> UserProfile:
        target = self._get_user(user_id)
        # 解锁同样是账号生命周期操作：secadmin 不得解锁特权账号，
        # 否则可反复清除策略施加的登录锁定。
        self._ensure_role_manageable(
            actor,
            target.role,
            AuditAction.ACCOUNT_UNLOCK,
            target.username,
            trusted=False,
            ip=ip,
            user_agent=user_agent,
        )
        self.store.update_user_security(
            target.id, failed_attempts=0, locked_until=None
        )
        self._record(
            user_id=actor.id,
            action=AuditAction.ACCOUNT_UNLOCK,
            resource=target.username,
            detail={
                "target_user_id": target.id,
                "username": target.username,
                "ip": ip,
                "user_agent": user_agent,
            },
        )
        return self.auth.profile_for(target)

    # ---- 内部 ----

    @staticmethod
    def _validate_username(username: str) -> None:
        if not username:
            raise ValidationError("用户名不能为空")
        if len(username) > 64:
            raise ValidationError("用户名长度不能超过 64 个字符")
        if any(char.isspace() for char in username):
            raise ValidationError("用户名不能包含空白字符")

    @staticmethod
    def _validate_role(role: str) -> None:
        if role not in MANAGED_ROLES:
            raise ValidationError(
                "角色必须是 sysadmin / secadmin / auditor / analyst / guest 之一"
            )

    @staticmethod
    def _generate_password(username: str) -> str:
        for _ in range(20):
            candidate = generate_temporary_password()
            if not validate_password(candidate, username):
                return candidate
        raise RuntimeError("临时密码生成失败")  # pragma: no cover - 理论不可达

    def _audit_denied(
        self,
        actor: User,
        action: str,
        target: str,
        reason: str,
        *,
        ip: str = "",
        user_agent: str = "",
    ) -> None:
        """记录被拒绝的用户管理尝试（审计要求覆盖失败的重要操作）。"""
        self._record(
            user_id=actor.id,
            action=action,
            resource=target,
            detail={
                "username": target,
                "reason": reason,
                "ip": ip,
                "user_agent": user_agent,
            },
            outcome="denied",
        )

    def _record(
        self,
        *,
        user_id: str,
        action: str,
        resource: str = "",
        detail: dict | None = None,
        outcome: str = "ok",
    ) -> None:
        if self._audit is not None:
            self._audit.record(
                user_id=user_id,
                action=action,
                resource=resource,
                detail=detail or {},
                outcome=outcome,
            )
