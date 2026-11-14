"""认证用例（等保三级）：登录、会话校验、修改口令与登出。

- 口令 PBKDF2-HMAC-SHA256（600k，随机盐）；
- 连续失败锁定、90 天轮换、首登/重置强制改密；
- 服务端仅存会话令牌 SHA-256 哈希，支持即时吊销与并发上限。
"""
from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import (
    AuthenticationError,
    PermissionDeniedError,
    ValidationError,
)
from finrag_saturn.core.protocols import AuditLogger, AuthStore
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.core.security.password_policy import validate_password
from finrag_saturn.core.security.passwords import hash_password, verify_password
from finrag_saturn.types import AuthSession, User

SCOPE_FULL = "full"
SCOPE_PASSWORD_CHANGE = "password_change"
PASSWORD_CHANGE_MINUTES = 10
MAX_SESSIONS_PER_USER = 3
LOGIN_ERROR_MESSAGE = "用户名或密码错误"
ALLOWED_LOGIN_ROLES = frozenset({"sysadmin", "secadmin", "auditor"})
# 未知/禁用/锁定账号也执行一次等价 PBKDF2 校验，避免以响应时间枚举账号状态。
_DUMMY_PASSWORD_HASH = (
    "pbkdf2_sha256$600000$0kzg+I70NdZGPzXD9HGs4g==$"
    "3ICNwZkfygdLkzjt7EDf0A99P/iH9mesnz/QliOiaEc="
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_timestamp(value: str | None) -> datetime | None:
    """解析 ISO 时间；非法值返回 None。"""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass
class UserProfile:
    """对外用户视图（安全字段可展示部分，不含口令哈希）。"""

    user: User
    must_change_password: bool = False
    locked: bool = False
    locked_until: str | None = None
    last_login_at: str | None = None
    password_changed_at: str | None = None


@dataclass
class LoginResult:
    token: str
    expires_at: str
    must_change_password: bool
    profile: UserProfile
    scope: str = SCOPE_FULL


class AuthService:
    def __init__(
        self,
        store: AuthStore,
        *,
        settings: Settings | None = None,
        audit_logger: AuditLogger | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self.settings = settings or Settings()
        self._audit = AuditService(audit_logger) if audit_logger is not None else None
        self._now = now or _utcnow

    # ---- 视图 ----

    def profile_for(self, user: User) -> UserProfile:
        security = self.store.get_user_security(user.id) or {}
        changed_at = security.get("password_changed_at")
        locked_until = security.get("locked_until")
        locked_deadline = parse_timestamp(locked_until)
        must_change = bool(security.get("must_change_password")) or (
            self._password_expired(security)
        )
        return UserProfile(
            user=user,
            must_change_password=must_change,
            locked=bool(locked_deadline and locked_deadline > self._now()),
            locked_until=locked_until,
            last_login_at=security.get("last_login_at"),
            password_changed_at=changed_at,
        )

    def _password_expired(self, security: dict) -> bool:
        if not security.get("password_hash"):
            return False
        days = self.settings.password_rotation_days
        if days <= 0:
            return False
        changed = parse_timestamp(security.get("password_changed_at"))
        if changed is None:
            return True
        return self._now() >= changed + timedelta(days=days)

    # ---- 登录 ----

    def login(
        self,
        username: str,
        password: str,
        *,
        ip: str = "",
        user_agent: str = "",
    ) -> LoginResult:
        clean_username = (username or "").strip()
        user = self.store.get_user_by_username(clean_username) if clean_username else None
        if user is None:
            verify_password(password, _DUMMY_PASSWORD_HASH)
            self._record(
                user_id="",
                action=AuditAction.LOGIN_FAILED,
                detail={
                    "username": clean_username,
                    "reason": "unknown_user",
                    "ip": ip,
                    "user_agent": user_agent,
                },
                outcome="failed",
            )
            raise AuthenticationError(LOGIN_ERROR_MESSAGE)

        security = self.store.get_user_security(user.id) or {}
        locked_deadline = parse_timestamp(security.get("locked_until"))
        stored_hash = str(security.get("password_hash") or "")
        now = self._now()

        if user.disabled:
            verify_password(password, stored_hash or _DUMMY_PASSWORD_HASH)
            self._record_login_failure_audit(
                user, reason="disabled", ip=ip, user_agent=user_agent
            )
            raise AuthenticationError(LOGIN_ERROR_MESSAGE)

        if locked_deadline is not None and locked_deadline > now:
            verify_password(password, stored_hash or _DUMMY_PASSWORD_HASH)
            self._record_login_failure_audit(
                user,
                reason="locked",
                ip=ip,
                user_agent=user_agent,
                extra={"locked_until": security.get("locked_until")},
            )
            raise AuthenticationError(LOGIN_ERROR_MESSAGE)

        if locked_deadline is not None:
            # 锁定已到期：清零后重新给足失败次数。
            self.store.reset_login_failure(user.id)
            security = self.store.get_user_security(user.id) or {}
            stored_hash = str(security.get("password_hash") or "")

        if not stored_hash or not verify_password(password, stored_hash):
            state = self.store.record_login_failure(
                user.id,
                max_failures=self.settings.auth_max_failures,
                lock_minutes=self.settings.auth_lock_minutes,
            )
            detail = {
                "username": user.username,
                "reason": "bad_password",
                "failed_attempts": state["failed_attempts"],
                "ip": ip,
                "user_agent": user_agent,
            }
            if state["locked_until"]:
                # 锁定即吊销该账号全部现有会话，避免已登录会话继续使用。
                self.store.prune_user_auth_sessions(user.id, keep=0)
                self._record(
                    user_id=user.id,
                    action=AuditAction.ACCOUNT_LOCKED,
                    resource="auth",
                    detail={
                        **detail,
                        "locked_until": state["locked_until"],
                        "max_failures": self.settings.auth_max_failures,
                    },
                    outcome="locked",
                )
            self._record(
                user_id=user.id,
                action=AuditAction.LOGIN_FAILED,
                resource="auth",
                detail=detail,
                outcome="failed",
            )
            raise AuthenticationError(LOGIN_ERROR_MESSAGE)

        if user.role not in ALLOWED_LOGIN_ROLES:
            self._record(
                user_id=user.id,
                action=AuditAction.LOGIN_FAILED,
                resource="auth",
                detail={
                    "username": user.username,
                    "reason": "role_not_allowed",
                    "role": user.role,
                    "ip": ip,
                    "user_agent": user_agent,
                },
                outcome="denied",
            )
            raise PermissionDeniedError("该账号角色不允许登录管理端")

        self.store.reset_login_failure(user.id, last_login_at=now.isoformat())
        profile = self.profile_for(user)
        scope = SCOPE_PASSWORD_CHANGE if profile.must_change_password else SCOPE_FULL
        minutes = (
            PASSWORD_CHANGE_MINUTES
            if scope == SCOPE_PASSWORD_CHANGE
            else max(self.settings.auth_session_hours, 0) * 60
        )
        expires_at = now + timedelta(minutes=minutes)
        token = secrets.token_urlsafe(32)
        self.store.save_auth_session(
            AuthSession(
                token_hash=hash_token(token),
                user_id=user.id,
                created_at=now.isoformat(),
                expires_at=expires_at.isoformat(),
                last_seen_at=now.isoformat(),
                scope=scope,
            )
        )
        self.store.prune_user_auth_sessions(user.id, keep=MAX_SESSIONS_PER_USER)
        self._record(
            user_id=user.id,
            action=AuditAction.AUTH_LOGIN,
            resource="auth",
            detail={
                "username": user.username,
                "role": user.role,
                "scope": scope,
                "ip": ip,
                "user_agent": user_agent,
            },
        )
        return LoginResult(
            token=token,
            expires_at=expires_at.isoformat(),
            must_change_password=profile.must_change_password,
            profile=profile,
            scope=scope,
        )

    def _record_login_failure_audit(
        self,
        user: User,
        *,
        reason: str,
        ip: str,
        user_agent: str,
        extra: dict | None = None,
    ) -> None:
        detail = {
            "username": user.username,
            "reason": reason,
            "ip": ip,
            "user_agent": user_agent,
        }
        detail.update(extra or {})
        self._record(
            user_id=user.id,
            action=AuditAction.LOGIN_FAILED,
            resource="auth",
            detail=detail,
            outcome="failed",
        )

    # ---- 会话校验 ----

    def authenticate(self, token: str) -> tuple[User, AuthSession]:
        if not token:
            raise AuthenticationError("认证令牌无效或已过期")
        token_digest = hash_token(token)
        session = self.store.get_auth_session(token_digest)
        if session is None:
            raise AuthenticationError("认证令牌无效或已过期")
        now = self._now()
        expires_at = parse_timestamp(session.expires_at)
        if expires_at is None or now >= expires_at:
            self.store.delete_auth_session(token_digest)
            raise AuthenticationError("认证令牌无效或已过期")
        last_seen = parse_timestamp(session.last_seen_at)
        idle_minutes = max(self.settings.auth_idle_minutes, 0)
        if last_seen is None or now > last_seen + timedelta(minutes=idle_minutes):
            self.store.delete_auth_session(token_digest)
            raise AuthenticationError("会话空闲超时，请重新登录")
        user = self.store.get_user_by_id(session.user_id)
        if user is None or user.disabled:
            self.store.delete_auth_session(token_digest)
            raise AuthenticationError("认证令牌无效或已过期")
        self.store.touch_auth_session(token_digest, last_seen_at=now.isoformat())
        return user, session

    # ---- 修改口令 / 登出 ----

    def change_password(
        self,
        token: str,
        old_password: str,
        new_password: str,
        *,
        ip: str = "",
        user_agent: str = "",
    ) -> None:
        user, _ = self.authenticate(token)
        security = self.store.get_user_security(user.id) or {}
        current_hash = str(security.get("password_hash") or "")
        if not verify_password(old_password, current_hash):
            self._record(
                user_id=user.id,
                action=AuditAction.PASSWORD_CHANGE,
                resource="auth",
                detail={
                    "username": user.username,
                    "reason": "wrong_old_password",
                    "ip": ip,
                    "user_agent": user_agent,
                },
                outcome="denied",
            )
            raise AuthenticationError("原密码不正确")

        errors = validate_password(new_password, user.username)
        if errors:
            self._record(
                user_id=user.id,
                action=AuditAction.PASSWORD_CHANGE,
                resource="auth",
                detail={
                    "username": user.username,
                    "reason": "policy",
                    "errors": errors,
                    "ip": ip,
                    "user_agent": user_agent,
                },
                outcome="denied",
            )
            raise ValidationError("；".join(errors))

        reuse_reason = ""
        if current_hash and verify_password(new_password, current_hash):
            reuse_reason = "新密码不能与当前密码相同"
        else:
            for old_hash in self.store.list_password_history(user.id, limit=5):
                if verify_password(new_password, old_hash):
                    reuse_reason = "新密码不能与最近 5 次使用过的密码相同"
                    break
        if reuse_reason:
            self._record(
                user_id=user.id,
                action=AuditAction.PASSWORD_CHANGE,
                resource="auth",
                detail={
                    "username": user.username,
                    "reason": "password_reuse",
                    "ip": ip,
                    "user_agent": user_agent,
                },
                outcome="denied",
            )
            raise ValidationError(reuse_reason)

        self.store.set_password(user.id, hash_password(new_password))
        if current_hash:
            self.store.add_password_history(user.id, current_hash)
        self.store.prune_user_auth_sessions(user.id, keep=0)
        self._record(
            user_id=user.id,
            action=AuditAction.PASSWORD_CHANGE,
            resource="auth",
            detail={
                "username": user.username,
                "ip": ip,
                "user_agent": user_agent,
            },
        )

    def logout(
        self,
        token: str,
        user: User,
        *,
        ip: str = "",
        user_agent: str = "",
    ) -> None:
        self.store.delete_auth_session(hash_token(token))
        self._record(
            user_id=user.id,
            action=AuditAction.AUTH_LOGOUT,
            resource="auth",
            detail={
                "username": user.username,
                "ip": ip,
                "user_agent": user_agent,
            },
        )

    # ---- 内部 ----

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
