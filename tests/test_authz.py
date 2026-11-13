"""权限与审计（F-10/F-11）：授权矩阵、默认拒绝与 AUTH_DENY 留痕。"""
from __future__ import annotations

import pytest

from finrag_saturn.core.exceptions import PermissionDeniedError
from finrag_saturn.core.security.audit import AuditAction
from finrag_saturn.core.security.authz import RoleBasedAuthorizer
from finrag_saturn.types import AuditEvent, DataLevel, PermissionGrant, User


class FakeAuditLogger:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def log(self, event: AuditEvent) -> None:
        self.events.append(event)

    def query(self, **kwargs):
        return self.events


def _admin() -> User:
    return User(id="admin", username="admin", role="admin")


def test_admin_sees_everything() -> None:
    access = RoleBasedAuthorizer().access_filter(_admin())
    assert access.allowed_corpuses == frozenset({"*"})
    assert access.allowed_levels == frozenset(DataLevel)


def test_grants_union_by_role_and_dept() -> None:
    authorizer = RoleBasedAuthorizer(
        [
            PermissionGrant(subject="analyst", corpus_id="research", data_level=DataLevel.INTERNAL),
            PermissionGrant(
                subject="投研部",
                corpus_id="deal",
                data_level=DataLevel.SENSITIVE,
                subject_type="dept",
            ),
            PermissionGrant(subject="other", corpus_id="secret"),
        ]
    )
    user = User(id="u1", username="u1", dept="投研部", role="analyst")
    access = authorizer.access_filter(user)
    assert access.allowed_corpuses == frozenset({"research", "deal"})
    assert access.allowed_levels == frozenset({DataLevel.INTERNAL, DataLevel.SENSITIVE})

    no_grant = authorizer.access_filter(User(id="u2", username="u2", role="guest"))
    assert no_grant.allowed_corpuses == frozenset() and no_grant.allowed_levels == frozenset()


def test_disabled_user_denied_and_audited() -> None:
    logger = FakeAuditLogger()
    authorizer = RoleBasedAuthorizer(audit_logger=logger)
    user = User(id="u1", username="u1", disabled=True)

    assert authorizer.access_filter(user).allowed_corpuses == frozenset()
    with pytest.raises(PermissionDeniedError):
        authorizer.authorize(user, AuditAction.DOC_UPLOAD, "c1")
    assert logger.events[-1].action == AuditAction.AUTH_DENY
    assert logger.events[-1].outcome == "denied"


def test_admin_actions_require_admin_role() -> None:
    logger = FakeAuditLogger()
    authorizer = RoleBasedAuthorizer(audit_logger=logger)
    analyst = User(id="u2", username="u2", role="analyst")

    authorizer.authorize(_admin(), AuditAction.DOC_UPLOAD, "c1")  # 不抛错
    with pytest.raises(PermissionDeniedError):
        authorizer.authorize(analyst, AuditAction.DOC_DELETE, "d1")
    with pytest.raises(PermissionDeniedError):
        authorizer.authorize(analyst, AuditAction.AUDIT_VIEW, "audit")

    auditor = User(id="u3", username="u3", role="auditor")
    authorizer.authorize(auditor, AuditAction.AUDIT_VIEW, "audit")  # 审计员可查
    assert len(logger.events) == 2
    assert {event.detail["attempted_action"] for event in logger.events} == {
        AuditAction.DOC_DELETE,
        AuditAction.AUDIT_VIEW,
    }
