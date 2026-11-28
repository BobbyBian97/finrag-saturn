"""审计用例封装（F-11）：事件清单见设计书 10.3。"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from finrag_saturn.core.protocols import AuditLogger
from finrag_saturn.observability import monitor
from finrag_saturn.types import AuditEvent


class AuditAction:
    """审计动作常量（FRS-RA-003 10.3）。"""

    QUERY = "QUERY"
    ANSWER = "ANSWER"
    REFUSAL = "REFUSAL"
    FILE_UPLOAD = "FILE_UPLOAD"
    DOC_UPLOAD = "DOC_UPLOAD"
    DOC_DELETE = "DOC_DELETE"
    DOC_READ = "DOC_READ"
    DOC_UPDATE = "DOC_UPDATE"
    INDEX_REBUILD = "INDEX_REBUILD"
    INDEX_READ = "INDEX_READ"
    AUTH_DENY = "AUTH_DENY"
    AUDIT_VIEW = "AUDIT_VIEW"
    # 会话与账号生命周期（等保 10.3）
    AUTH_LOGIN = "AUTH_LOGIN"
    AUTH_LOGOUT = "AUTH_LOGOUT"
    LOGIN_FAILED = "LOGIN_FAILED"
    ACCOUNT_LOCKED = "ACCOUNT_LOCKED"
    PASSWORD_CHANGE = "PASSWORD_CHANGE"
    PASSWORD_RESET = "PASSWORD_RESET"
    USER_CREATE = "USER_CREATE"
    USER_UPDATE = "USER_UPDATE"
    ACCOUNT_UNLOCK = "ACCOUNT_UNLOCK"
    # TOTP 双因素生命周期（T3）：detail 绝不含 secret/otpauth/验证码。
    TOTP_ENROLL = "TOTP_ENROLL"
    TOTP_ENABLE = "TOTP_ENABLE"
    TOTP_DISABLE = "TOTP_DISABLE"
    # 3a：密文解密失败（主密钥不匹配/密文损坏，fail-closed）；detail 仅
    # username/reason，绝不含密文/密钥原文。
    TOTP_SECRET_ERROR = "TOTP_SECRET_ERROR"


class AuditService:
    """构造并落盘审计事件；拒答同样入审计。"""

    def __init__(self, logger: AuditLogger) -> None:
        self.logger = logger

    def record(
        self,
        *,
        user_id: str,
        action: str,
        resource: str = "",
        detail: dict[str, Any] | None = None,
        outcome: str = "ok",
    ) -> None:
        with monitor.span("audit.record", action=action, outcome=outcome):
            self.logger.log(
                AuditEvent(
                    id=uuid.uuid4().hex,
                    ts=datetime.now(timezone.utc).isoformat(),
                    user_id=user_id,
                    action=action,
                    resource=resource,
                    detail=detail or {},
                    outcome=outcome,
                )
            )

    def query(
        self,
        *,
        user_id: str | None = None,
        action: str | None = None,
        since: str | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        return self.logger.query(
            user_id=user_id, action=action, since=since, limit=limit
        )
