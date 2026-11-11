"""权限模型（F-10）：角色×部门×语料×分级静态授权，检索前置过滤（R-03 最小权限）。"""
from __future__ import annotations

from collections.abc import Iterable

from finrag_saturn.core.protocols import Authorizer
from finrag_saturn.types import AccessFilter, User


class RoleBasedAuthorizer(Authorizer):
    """基于 PermissionGrant 矩阵的授权器。M3（治理补全）里程碑实现。"""

    def __init__(self, grants: Iterable = ()) -> None:
        self.grants = list(grants)

    def access_filter(self, user: User) -> AccessFilter:
        raise NotImplementedError("M3 治理补全实现（FRS-RA-003 第 13 章）")

    def authorize(self, user: User, action: str, resource: str) -> None:
        raise NotImplementedError("M3 治理补全实现（FRS-RA-003 第 13 章）")
