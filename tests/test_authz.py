"""权限与审计（F-10/F-11）：三权分立动作矩阵、默认拒绝与 AUTH_DENY 留痕。"""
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


def _user(role: str = "", *, user_id: str = "u1") -> User:
    return User(id=user_id, username=user_id, role=role)


def _sysadmin() -> User:
    return _user("sysadmin")


def test_sysadmin_sees_everything() -> None:
    access = RoleBasedAuthorizer().access_filter(_sysadmin())
    assert access.allowed_corpuses == frozenset({"*"})
    assert access.allowed_levels == frozenset(DataLevel)


def test_secadmin_and_auditor_have_no_corpus_access() -> None:
    authorizer = RoleBasedAuthorizer(
        [
            PermissionGrant(
                subject="secadmin", corpus_id="research", data_level=DataLevel.INTERNAL
            ),
            PermissionGrant(
                subject="auditor", corpus_id="deal", data_level=DataLevel.SENSITIVE
            ),
        ]
    )
    for role in ("secadmin", "auditor"):
        access = authorizer.access_filter(_user(role))
        assert access.allowed_corpuses == frozenset()
        assert access.allowed_levels == frozenset()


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


def test_grants_are_pairwise_not_cartesian() -> None:
    """角色/部门 grant 必须按 (语料, 分级) 成对生效，不得做笛卡尔积。"""
    authorizer = RoleBasedAuthorizer(
        [
            PermissionGrant(
                subject="analyst",
                corpus_id="research",
                data_level=DataLevel.INTERNAL,
            ),
            PermissionGrant(
                subject="投研部",
                corpus_id="deal",
                data_level=DataLevel.SENSITIVE,
                subject_type="dept",
            ),
        ]
    )
    access = authorizer.access_filter(
        User(id="u1", username="u1", dept="投研部", role="analyst")
    )
    assert access.allows("research", DataLevel.INTERNAL)
    assert access.allows("deal", DataLevel.SENSITIVE)
    assert not access.allows("research", DataLevel.SENSITIVE)
    assert not access.allows("deal", DataLevel.INTERNAL)
    assert not access.allows("other", DataLevel.INTERNAL)

    # sysadmin 通配全部语料 × 全部级别；分离角色默认拒绝。
    sys_access = RoleBasedAuthorizer().access_filter(_sysadmin())
    assert sys_access.allows("any-corpus", DataLevel.SENSITIVE)
    assert RoleBasedAuthorizer().access_filter(_user("secadmin")).is_empty


def test_disabled_user_denied_and_audited() -> None:
    logger = FakeAuditLogger()
    authorizer = RoleBasedAuthorizer(audit_logger=logger)
    user = User(id="u1", username="u1", disabled=True)

    assert authorizer.access_filter(user).allowed_corpuses == frozenset()
    with pytest.raises(PermissionDeniedError):
        authorizer.authorize(user, AuditAction.DOC_UPLOAD, "c1")
    assert logger.events[-1].action == AuditAction.AUTH_DENY
    assert logger.events[-1].outcome == "denied"


_MATRIX = {
    "sysadmin": {
        AuditAction.DOC_UPLOAD: True,
        AuditAction.DOC_DELETE: True,
        AuditAction.INDEX_REBUILD: True,
        AuditAction.AUDIT_VIEW: False,
    },
    "secadmin": {
        AuditAction.DOC_UPLOAD: False,
        AuditAction.DOC_DELETE: False,
        AuditAction.INDEX_REBUILD: False,
        AuditAction.AUDIT_VIEW: False,
    },
    "auditor": {
        AuditAction.DOC_UPLOAD: False,
        AuditAction.DOC_DELETE: False,
        AuditAction.INDEX_REBUILD: False,
        AuditAction.AUDIT_VIEW: True,
    },
    "": {
        AuditAction.DOC_UPLOAD: False,
        AuditAction.DOC_DELETE: False,
        AuditAction.INDEX_REBUILD: False,
        AuditAction.AUDIT_VIEW: False,
    },
}


@pytest.mark.parametrize("role", list(_MATRIX))
def test_three_power_action_matrix(role: str) -> None:
    logger = FakeAuditLogger()
    authorizer = RoleBasedAuthorizer(audit_logger=logger)
    user = _user(role)
    for action, allowed in _MATRIX[role].items():
        if allowed:
            authorizer.authorize(user, action, "r1")
        else:
            with pytest.raises(PermissionDeniedError):
                authorizer.authorize(user, action, "r1")
    denied_count = sum(1 for allowed in _MATRIX[role].values() if not allowed)
    assert len(logger.events) == denied_count
    assert {event.detail["attempted_action"] for event in logger.events} == {
        action for action, allowed in _MATRIX[role].items() if not allowed
    }


@pytest.mark.parametrize(
    "role,allowed",
    [("sysadmin", True), ("secadmin", False), ("auditor", False), ("", False)],
)
def test_file_upload_action_matrix(role: str, allowed: bool) -> None:
    logger = FakeAuditLogger()
    authorizer = RoleBasedAuthorizer(audit_logger=logger)
    user = _user(role)
    if allowed:
        authorizer.authorize(user, AuditAction.FILE_UPLOAD, "files")
        assert logger.events == []
    else:
        with pytest.raises(PermissionDeniedError):
            authorizer.authorize(user, AuditAction.FILE_UPLOAD, "files")
        assert logger.events[-1].action == AuditAction.AUTH_DENY
        assert logger.events[-1].detail["attempted_action"] == AuditAction.FILE_UPLOAD
        assert logger.events[-1].outcome == "denied"
