"""审计用例封装（F-11）：事件清单见设计书 10.3。"""
from __future__ import annotations

from typing import Any

from finrag_saturn.core.protocols import AuditLogger


class AuditService:
    """构造并落盘审计事件；拒答同样入审计。M3 实现。"""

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
        raise NotImplementedError("M3 治理补全实现（FRS-RA-003 第 13 章）")
