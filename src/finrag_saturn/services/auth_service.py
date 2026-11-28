"""认证用例（等保三级）：登录、会话校验、修改口令与登出、TOTP 双因素。

- 口令 PBKDF2-HMAC-SHA256（600k，随机盐）；
- 连续失败锁定、90 天轮换、首登/重置强制改密；
- 服务端仅存会话令牌 SHA-256 哈希，支持即时吊销与并发上限；
- TOTP（T3，RFC 6238）：仅 sysadmin/secadmin，默认关闭（FINRAG_TOTP_ENABLE）；
  ±1 步容忍、totp_last_step 单调锚点防重放（同一步的码只接受一次）；
  登录门与 verify/disable 的 TOTP 失败统一计入既有锁定阈值，成功清零
  （验证码只接受 ASCII 0-9，Unicode 数字一律按无效码处理，绝不抛 500）。

secret 存储说明（3a）：``totp_secret`` 落库一律经 SecretBox（AES-256-GCM，
``enc:v1:`` 前缀）——设置 FINRAG_TOTP_ENC_KEY 时写密文、读取时双读兼容
（旧明文原样返回）；dev/test 缺钥时保持明文兼容（一次性警告）。解密
失败 fail-closed：记审计后抛 SecretBoxError（不含密文/密钥原文）。
所有日志/审计 detail 绝不含 secret 或 otpauth URL。
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    SecretBoxError,
    TotpInvalidError,
    TotpRequiredError,
    ValidationError,
)
from finrag_saturn.core.protocols import AuditLogger, AuthStore
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.core.security.password_policy import validate_password
from finrag_saturn.core.security.passwords import hash_password, verify_password
from finrag_saturn.core.security.secret_box import SecretBox, load_key, looks_encrypted
from finrag_saturn.core.totp import (
    DEFAULT_DRIFT_STEPS,
    DEFAULT_PERIOD,
    generate_secret,
    otpauth_url,
    step_for,
    verify_totp,
)
from finrag_saturn.types import AuthSession, User

SCOPE_FULL = "full"
SCOPE_PASSWORD_CHANGE = "password_change"
PASSWORD_CHANGE_MINUTES = 10
MAX_SESSIONS_PER_USER = 3
LOGIN_ERROR_MESSAGE = "用户名或密码错误"
ADMIN_LOGIN_ROLES = frozenset({"sysadmin", "secadmin", "auditor"})
# 问答端账号与三员严格互斥（同一账号不能跨端使用）：问答端只认普通用户/游客，
# 管理端只认三员；两端 API 侧同样按角色拦截（见 api.deps）。
QA_LOGIN_ROLES = frozenset({"analyst", "guest"})
ALLOWED_LOGIN_ROLES = ADMIN_LOGIN_ROLES
# TOTP 双因素仅面向系统管理员/安全管理员（auditor 不绑定）。
TOTP_ROLES = frozenset({"sysadmin", "secadmin"})
TOTP_REQUIRED_MESSAGE = "该账号已启用动态口令（TOTP），请输入验证码后重新登录"
TOTP_INVALID_MESSAGE = "动态口令错误或已失效，请确认后重试"
# dev/test 缺主密钥时落明文：仅警告一次（模块级去重），避免每请求刷屏。
_PLAINTEXT_SECRET_WARNED = False


def _warn_plaintext_totp_once() -> None:
    global _PLAINTEXT_SECRET_WARNED
    if not _PLAINTEXT_SECRET_WARNED:
        _PLAINTEXT_SECRET_WARNED = True
        logging.getLogger("finrag").warning(
            "FINRAG_TOTP_ENC_KEY 未设置：totp_secret 以明文落库（仅限 dev/test "
            "兼容；FINRAG_ENV=prod 缺此键会在启动配置校验时失败）"
        )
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


@dataclass(frozen=True)
class TotpStatus:
    """当前账号 TOTP 绑定状态（不含 secret）。"""

    enabled: bool
    pending: bool
    confirmed_at: str | None = None
    issuer: str = ""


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
        # 3a：TOTP 密钥密封器（配置校验已保证 base64/32B 合法）；缺钥 =
        # dev/test 明文兼容路径。存储层保持哑存储，加解密只在本服务发生。
        self._secret_box: SecretBox | None = (
            SecretBox(load_key(self.settings.totp_enc_key))
            if self.settings.totp_enc_key
            else None
        )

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
        totp_code: str | None = None,
        client: str = "admin",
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

        allowed_roles = QA_LOGIN_ROLES if client == "qa" else ADMIN_LOGIN_ROLES
        if user.role not in allowed_roles:
            self._record(
                user_id=user.id,
                action=AuditAction.LOGIN_FAILED,
                resource="auth",
                detail={
                    "username": user.username,
                    "reason": "role_not_allowed",
                    "role": user.role,
                    "client": client,
                    "ip": ip,
                    "user_agent": user_agent,
                },
                outcome="denied",
            )
            target = "问答端" if client == "qa" else "管理端"
            raise PermissionDeniedError(f"该账号角色不允许登录{target}")

        # T3 TOTP 登录门：仅在全局开关开启时生效；关闭时零额外查询，
        # 登录行为与现状逐字节一致。
        if self.settings.totp_enable:
            self._login_totp_gate(
                user, code=totp_code, ip=ip, user_agent=user_agent
            )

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

    # ---- TOTP 双因素（T3）----

    def _encrypt_totp_secret(self, secret: str) -> str:
        """落库前封装：有主密钥一律写密文；dev/test 缺钥写明文并警告一次。"""
        if self._secret_box is None:
            _warn_plaintext_totp_once()
            return secret
        return self._secret_box.seal(secret)

    def _decrypt_totp_secret(
        self,
        stored: str,
        *,
        user: User | None = None,
    ) -> str:
        """读取侧封装：双读兼容（旧明文原样返回）；解密失败 fail-closed。

        密钥不匹配/密文损坏时记审计（detail 仅 username/reason，绝不含
        密文/密钥原文）后抛 ``SecretBoxError``（对外 500），绝不静默当
        空值——静默会把已启用 TOTP 的账号误判为「未绑定」从而绕过二因素。
        """
        if self._secret_box is None or not looks_encrypted(stored):
            return str(stored)
        try:
            return self._secret_box.unseal(stored)
        except SecretBoxError:
            self._record(
                user_id=user.id if user else "",
                action=AuditAction.TOTP_SECRET_ERROR,
                resource="auth",
                detail={
                    "username": user.username if user else "",
                    "reason": "totp_secret_unseal_failed",
                },
                outcome="failed",
            )
            raise

    def _totp_step(self) -> int:
        """当前步计数器（与注入时钟一致，测试可冻结时间）。"""
        return step_for(self._now().timestamp(), period=DEFAULT_PERIOD)

    def _totp_fail_reason(self, secret: str, code: str, *, step: int) -> str:
        """区分错码与重放：去掉锚点后可匹配 = 该码对应步已被消费。"""
        replayed = verify_totp(secret, code, step=step, last_step=None) is not None
        return "totp_replay" if replayed else "bad_totp"

    def _login_totp_gate(
        self,
        user: User,
        *,
        code: str | None,
        ip: str = "",
        user_agent: str = "",
    ) -> None:
        """已启用 TOTP 的账号：口令通过后必须提供有效且未消费的动态码。

        - 缺码 → TotpRequiredError（路由层转写 401 ``totp_required``）；
        - 错码/重放 → 计入登录失败（走既有锁定阈值）并 TotpInvalidError
          （401 ``invalid_totp``）；
        - 命中后 ``totp_last_step`` 单调推进到实际匹配步（±1 步容忍）。
        审计 detail 绝不含 secret/验证码原文。
        """
        totp = self.store.get_user_totp(user.id) or {}
        if not totp.get("totp_enabled") or not totp.get("totp_secret"):
            return
        secret = self._decrypt_totp_secret(
            str(totp.get("totp_secret") or ""), user=user
        )
        if not code:
            raise TotpRequiredError(TOTP_REQUIRED_MESSAGE)
        step = self._totp_step()
        matched = verify_totp(
            secret,
            code,
            step=step,
            last_step=totp.get("totp_last_step"),
            drift_steps=DEFAULT_DRIFT_STEPS,
        )
        if matched is None:
            reason = self._totp_fail_reason(secret, code, step=step)
            state = self.store.record_login_failure(
                user.id,
                max_failures=self.settings.auth_max_failures,
                lock_minutes=self.settings.auth_lock_minutes,
            )
            detail = {
                "username": user.username,
                "reason": reason,
                "failed_attempts": state["failed_attempts"],
                "ip": ip,
                "user_agent": user_agent,
            }
            if state["locked_until"]:
                self.store.prune_user_auth_sessions(user.id, keep=0)
                self._record(
                    user_id=user.id,
                    action=AuditAction.ACCOUNT_LOCKED,
                    resource="auth",
                    detail={**detail, "locked_until": state["locked_until"]},
                    outcome="locked",
                )
            self._record(
                user_id=user.id,
                action=AuditAction.LOGIN_FAILED,
                resource="auth",
                detail=detail,
                outcome="failed",
            )
            raise TotpInvalidError(TOTP_INVALID_MESSAGE)
        if not self.store.advance_totp_last_step(user.id, matched):
            # 并发请求已消费同一验证码：按重放处理（同样计入锁定阈值）。
            state = self.store.record_login_failure(
                user.id,
                max_failures=self.settings.auth_max_failures,
                lock_minutes=self.settings.auth_lock_minutes,
            )
            self._record(
                user_id=user.id,
                action=AuditAction.LOGIN_FAILED,
                resource="auth",
                detail={
                    "username": user.username,
                    "reason": "totp_replay",
                    "failed_attempts": state["failed_attempts"],
                    "ip": ip,
                    "user_agent": user_agent,
                },
                outcome="failed",
            )
            raise TotpInvalidError(TOTP_INVALID_MESSAGE)

    def totp_status(self, user: User) -> TotpStatus:
        """当前账号绑定状态；pending = 已生成密钥但尚未验证启用。"""
        totp = self.store.get_user_totp(user.id) or {}
        has_secret = bool(totp.get("totp_secret"))
        enabled = bool(totp.get("totp_enabled")) and has_secret
        return TotpStatus(
            enabled=enabled,
            pending=has_secret and not enabled,
            confirmed_at=totp.get("totp_confirmed_at"),
            issuer=self.settings.totp_issuer,
        )

    def _totp_manage_gate(self, user: User) -> None:
        """管理端 TOTP 操作的公共前置：开关关闭 404、角色不符 403。"""
        if not self.settings.totp_enable:
            raise NotFoundError("TOTP 双因素认证未启用")
        if user.role not in TOTP_ROLES:
            raise PermissionDeniedError("仅系统管理员/安全管理员可管理 TOTP")

    def _count_totp_failure(
        self,
        user: User,
        *,
        action: str,
        reason: str,
        ip: str = "",
        user_agent: str = "",
    ) -> None:
        """verify/disable 校验失败计入既有登录锁定阈值（R4 复测修复）。

        持有效会话者原本可对 /totp/verify|disable 以 auth_cpm 盲试 6 位码；
        现与登录门同款语义：失败累计走 ``record_login_failure``（同一阈值
        ``auth_max_failures``/``auth_lock_minutes``），达到阈值即锁定并吊销
        全部会话；任意一次成功由调用方 ``reset_login_failure`` 清零——正常
        用户偶尔输错不会锁死。审计 action 与失败前的 TOTP_ENABLE/TOTP_DISABLE
        保持一致，只追加 failed_attempts/locked_until 字段；detail 绝不含
        secret/验证码原文。
        """
        state = self.store.record_login_failure(
            user.id,
            max_failures=self.settings.auth_max_failures,
            lock_minutes=self.settings.auth_lock_minutes,
        )
        detail = {
            "username": user.username,
            "reason": reason,
            "failed_attempts": state["failed_attempts"],
            "ip": ip,
            "user_agent": user_agent,
        }
        if state["locked_until"]:
            self.store.prune_user_auth_sessions(user.id, keep=0)
            self._record(
                user_id=user.id,
                action=AuditAction.ACCOUNT_LOCKED,
                resource="auth",
                detail={**detail, "locked_until": state["locked_until"]},
                outcome="locked",
            )
        self._record(
            user_id=user.id,
            action=action,
            resource="auth",
            detail=detail,
            outcome="failed",
        )

    def totp_enroll(
        self,
        user: User,
        *,
        ip: str = "",
        user_agent: str = "",
    ) -> tuple[str, str]:
        """生成新密钥（未启用可重复 enroll 覆盖；已启用需先 disable）。

        返回 (secret, otpauth_url)；二者仅通过本响应一次性下发给绑定
        用户，绝不写入日志/审计。
        """
        self._totp_manage_gate(user)
        existing = self.store.get_user_totp(user.id) or {}
        if existing.get("totp_enabled") and existing.get("totp_secret"):
            raise ConflictError("TOTP 已启用，请先禁用后再重新绑定")
        secret = generate_secret()
        # 绑定流程对用户透明：下发 otpauth 用明文，落库写密文。
        self.store.set_user_totp_secret(
            user.id, self._encrypt_totp_secret(secret)
        )
        url = otpauth_url(
            secret, account=user.username, issuer=self.settings.totp_issuer
        )
        self._record(
            user_id=user.id,
            action=AuditAction.TOTP_ENROLL,
            resource="auth",
            detail={
                "username": user.username,
                "role": user.role,
                "ip": ip,
                "user_agent": user_agent,
            },
        )
        return secret, url

    def totp_verify(
        self,
        user: User,
        code: str,
        *,
        ip: str = "",
        user_agent: str = "",
        session_token: str | None = None,
    ) -> None:
        """校验 6 位码 → enabled=true 并记录 confirmed_at；失败 401。

        失败（错码/重放/Unicode 等无效输入）计入既有锁定阈值，防止持会话
        者经本端点盲试；成功清零失败计数。
        """
        self._totp_manage_gate(user)
        totp = self.store.get_user_totp(user.id) or {}
        if not totp.get("totp_secret"):
            raise ValidationError("尚未生成 TOTP 密钥，请先绑定（enroll）")
        secret = self._decrypt_totp_secret(
            str(totp.get("totp_secret") or ""), user=user
        )
        step = self._totp_step()
        matched = verify_totp(
            secret,
            code,
            step=step,
            last_step=totp.get("totp_last_step"),
            drift_steps=DEFAULT_DRIFT_STEPS,
        )
        if matched is None:
            self._count_totp_failure(
                user,
                action=AuditAction.TOTP_ENABLE,
                reason=self._totp_fail_reason(secret, code, step=step),
                ip=ip,
                user_agent=user_agent,
            )
            raise TotpInvalidError(TOTP_INVALID_MESSAGE)
        confirmed_at = self._now().isoformat()
        if not self.store.confirm_user_totp(
            user.id, confirmed_at=confirmed_at, last_step=matched
        ):
            # 该步已被并发请求消费：按重放处理，不启用（同样计入锁定阈值）。
            self._count_totp_failure(
                user,
                action=AuditAction.TOTP_ENABLE,
                reason="totp_replay",
                ip=ip,
                user_agent=user_agent,
            )
            raise TotpInvalidError(TOTP_INVALID_MESSAGE)
        # 成功清零失败计数（复用登录成功语义；不动 last_login_at——
        # verify 不是登录）。
        self.store.reset_login_failure(user.id)
        # MFA 绑定完成即刻吊销其它旧会话：绑定前被盗的会话不能因启用
        # TOTP 而继续有效。保留**当前操作会话**（按 token 精确保留），
        # 而不是按 rowid 保留“最新登录”——否则多端登录时会把操作端踢下线。
        if session_token:
            self.store.prune_user_auth_sessions_except(
                user.id, hash_token(session_token)
            )
        else:  # pragma: no cover - 路由始终传 token；CLI/测试兜底
            self.store.prune_user_auth_sessions(user.id, keep=1)
        self._record(
            user_id=user.id,
            action=AuditAction.TOTP_ENABLE,
            resource="auth",
            detail={
                "username": user.username,
                "confirmed_at": confirmed_at,
                "ip": ip,
                "user_agent": user_agent,
            },
        )

    def totp_disable(
        self,
        user: User,
        code: str,
        *,
        ip: str = "",
        user_agent: str = "",
    ) -> None:
        """需有效动态码 → 清空 secret 并置 enabled=false。

        失败（错码/重放/Unicode 等无效输入）计入既有锁定阈值；成功清零
        失败计数。
        """
        self._totp_manage_gate(user)
        totp = self.store.get_user_totp(user.id) or {}
        if not totp.get("totp_secret"):
            raise ConflictError("该账号未绑定 TOTP")
        secret = self._decrypt_totp_secret(
            str(totp.get("totp_secret") or ""), user=user
        )
        step = self._totp_step()
        matched = verify_totp(
            secret,
            code,
            step=step,
            last_step=totp.get("totp_last_step"),
            drift_steps=DEFAULT_DRIFT_STEPS,
        )
        if matched is None:
            self._count_totp_failure(
                user,
                action=AuditAction.TOTP_DISABLE,
                reason=self._totp_fail_reason(secret, code, step=step),
                ip=ip,
                user_agent=user_agent,
            )
            raise TotpInvalidError(TOTP_INVALID_MESSAGE)
        if not self.store.advance_totp_last_step(user.id, matched):
            # 该步已被并发请求消费：按重放处理，不执行禁用（同样计入
            # 锁定阈值）。
            self._count_totp_failure(
                user,
                action=AuditAction.TOTP_DISABLE,
                reason="totp_replay",
                ip=ip,
                user_agent=user_agent,
            )
            raise TotpInvalidError(TOTP_INVALID_MESSAGE)
        self.store.disable_user_totp(user.id)
        # 成功清零失败计数（复用登录成功语义；不动 last_login_at）。
        self.store.reset_login_failure(user.id)
        self._record(
            user_id=user.id,
            action=AuditAction.TOTP_DISABLE,
            resource="auth",
            detail={
                "username": user.username,
                "ip": ip,
                "user_agent": user_agent,
            },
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
            # 会话本身有效，错误出在表单字段：用 400 而非 401，避免 UI
            # 把「原密码输错」误判为会话失效并踢回登录页。
            raise ValidationError("原密码不正确")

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
