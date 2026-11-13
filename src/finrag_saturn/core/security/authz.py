"""权限模型（F-10）：角色×部门×语料×分级静态授权，检索前置过滤（R-03 最小权限）。"""
from __future__ import annotations

from collections.abc import Iterable

from finrag_saturn.core.exceptions import PermissionDeniedError
from finrag_saturn.core.protocols import AuditLogger, Authorizer
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.types import AccessFilter, DataLevel, PermissionGrant, User


class RoleBasedAuthorizer(Authorizer):
    """基于 PermissionGrant 矩阵的授权器。

    - access_filter：并集角色的部门/角色授权，注入检索前置过滤；
    - authorize：管理类动作（上传/删除/重建/审计查看）独立把关；
    - 违规尝试记 AUTH_DENY 审计事件。
    """

    ADMIN_ROLE = "admin"
    AUDIT_ROLES = frozenset({"admin", "auditor"})
    ADMIN_ACTIONS = frozenset(
        {
            AuditAction.DOC_UPLOAD,
            AuditAction.DOC_DELETE,
            AuditAction.INDEX_REBUILD,
        }
    )

    def __init__(
        self,
        grants: Iterable[PermissionGrant] = (),
        *,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.grants = list(grants)
        self._audit = AuditService(audit_logger) if audit_logger is not None else None

    def access_filter(self, user: User) -> AccessFilter:
        if user.disabled:
            return AccessFilter()
        if user.role == self.ADMIN_ROLE:
            return AccessFilter(
                allowed_corpuses=frozenset({"*"}),
                allowed_levels=frozenset(DataLevel),
            )

        corpuses: set[str] = set()
        levels: set[DataLevel] = set()
        for grant in self.grants:
            matched = (
                grant.subject_type == "role" and grant.subject == user.role
            ) or (
                grant.subject_type == "dept"
                and bool(user.dept)
                and grant.subject == user.dept
            )
            if matched:
                corpuses.add(grant.corpus_id)
                levels.add(grant.data_level)
        return AccessFilter(
            allowed_corpuses=frozenset(corpuses), allowed_levels=frozenset(levels)
        )

    def authorize(self, user: User, action: str, resource: str) -> None:
        if user.disabled:
            self._deny(user, action, resource)
        if user.role == self.ADMIN_ROLE:
            return
        if action == AuditAction.AUDIT_VIEW:
            if user.role in self.AUDIT_ROLES:
                return
            self._deny(user, action, resource)
        if action in self.ADMIN_ACTIONS:
            self._deny(user, action, resource)

    def _deny(self, user: User, action: str, resource: str) -> None:
        if self._audit is not None:
            self._audit.record(
                user_id=user.id,
                action=AuditAction.AUTH_DENY,
                resource=resource,
                detail={"attempted_action": action, "role": user.role, "dept": user.dept},
                outcome="denied",
            )
        raise PermissionDeniedError(
            f"用户 {user.username or user.id} 无权执行 {action}"
        )
