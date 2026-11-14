"""审计路由（F-11）：按用户/动作/时间检索，查看行为本身留痕。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from finrag_saturn.api.deps import get_container, get_management_user
from finrag_saturn.api.schemas import AuditEventOut
from finrag_saturn.bootstrap import Container
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


@router.get("/events", response_model=list[AuditEventOut])
def list_events(
    user_id: str | None = None,
    action: str | None = None,
    since: str | None = None,
    limit: int = 100,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> list[AuditEventOut]:
    container.authorizer.authorize(user, AuditAction.AUDIT_VIEW, "audit")
    audit = AuditService(container.store)
    audit.record(
        user_id=user.id,
        action=AuditAction.AUDIT_VIEW,
        resource="audit",
        detail={"filters": {"user_id": user_id, "action": action, "since": since}},
    )
    events = audit.query(user_id=user_id, action=action, since=since, limit=limit)
    return [AuditEventOut.model_validate(event) for event in events]
