"""权限模型（F-10）：三权分立角色 × 部门 × 语料 × 分级静态授权。

- ``sysadmin``：系统管理员，文档上传/删除/索引重建 + 全语料访问；
- ``secadmin``：安全管理员，仅用户与安全管理（见 API 用户路由），不得访问语料；
- ``auditor``：安全审计员，仅审计查看（AUDIT_VIEW），不得业务操作。
"""
from __future__ import annotations

from collections.abc import Iterable

from finrag_saturn.core.exceptions import PermissionDeniedError
from finrag_saturn.core.protocols import AuditLogger, Authorizer
from finrag_saturn.core.security.audit import AuditAction, AuditService
from finrag_saturn.types import AccessFilter, DataLevel, PermissionGrant, User


class RoleBasedAuthorizer(Authorizer):
    """基于角色与 PermissionGrant 矩阵的授权器（默认拒绝）。"""

    SYSADMIN_ROLE = "sysadmin"
    SECADMIN_ROLE = "secadmin"
    AUDITOR_ROLE = "auditor"
    ADMIN_ROLE = SYSADMIN_ROLE  # 兼容旧引用（会话归属等）
    LOGIN_ROLES = frozenset({SYSADMIN_ROLE, SECADMIN_ROLE, AUDITOR_ROLE})
    SEPARATED_ROLES = frozenset({SECADMIN_ROLE, AUDITOR_ROLE})
    BUSINESS_ACTIONS = frozenset(
        {
            AuditAction.FILE_UPLOAD,
            AuditAction.DOC_UPLOAD,
            AuditAction.DOC_DELETE,
            AuditAction.DOC_READ,
            AuditAction.DOC_UPDATE,
            AuditAction.INDEX_REBUILD,
            AuditAction.INDEX_READ,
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
        if user.role == self.SYSADMIN_ROLE:
            return AccessFilter(
                allowed_corpuses=frozenset({"*"}),
                allowed_levels=frozenset(DataLevel),
                allowed_pairs=frozenset(
                    ("*", level) for level in DataLevel
                ),
            )
        if user.role in self.SEPARATED_ROLES:
            # 安全管理员/审计员不接触语料（三权分立）。
            return AccessFilter()

        pairs: set[tuple[str, DataLevel]] = set()
        for grant in self.grants:
            matched = (
                grant.subject_type == "role" and grant.subject == user.role
            ) or (
                grant.subject_type == "dept"
                and bool(user.dept)
                and grant.subject == user.dept
            )
            if matched:
                pairs.add((grant.corpus_id, grant.data_level))
        corpuses = {corpus for corpus, _ in pairs}
        levels = {level for _, level in pairs}
        return AccessFilter(
            allowed_corpuses=frozenset(corpuses),
            allowed_levels=frozenset(levels),
            allowed_pairs=frozenset(pairs),
        )

    def authorize(self, user: User, action: str, resource: str) -> None:
        if user.disabled:
            self._deny(user, action, resource)
        if action == AuditAction.AUDIT_VIEW:
            if user.role == self.AUDITOR_ROLE:
                return
            self._deny(user, action, resource)
        if action in self.BUSINESS_ACTIONS:
            if user.role == self.SYSADMIN_ROLE:
                return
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
