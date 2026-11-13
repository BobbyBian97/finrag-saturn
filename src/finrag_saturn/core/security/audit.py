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
    DOC_UPLOAD = "DOC_UPLOAD"
    DOC_DELETE = "DOC_DELETE"
    INDEX_REBUILD = "INDEX_REBUILD"
    AUTH_DENY = "AUTH_DENY"
    AUDIT_VIEW = "AUDIT_VIEW"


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
