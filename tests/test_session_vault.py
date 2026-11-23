"""SessionVault 纯逻辑单测：SID 签发/解析/吊销/过期与 TTL 推导。"""
from __future__ import annotations

import time

from finrag_saturn.config import Settings
from finrag_saturn.ui.session_vault import SessionVault, ttl_seconds_from_settings


def test_issue_resolve_roundtrip_and_distinct_sids() -> None:
    vault = SessionVault(ttl_seconds=60)
    sid_a = vault.issue("tok-a")
    sid_b = vault.issue("tok-b")

    assert sid_a != sid_b
    assert vault.resolve(sid_a) == "tok-a"
    assert vault.resolve(sid_b) == "tok-b"
    assert vault.resolve("unknown") is None
    assert vault.resolve("") is None
    assert vault.active_count() == 2


def test_revoke_and_clear() -> None:
    vault = SessionVault(ttl_seconds=60)
    sid = vault.issue("tok")

    vault.revoke(sid)
    assert vault.resolve(sid) is None

    sid = vault.issue("tok")
    vault.clear()
    assert vault.resolve(sid) is None
    assert vault.active_count() == 0


def test_expired_entry_is_pruned_on_resolve() -> None:
    vault = SessionVault(ttl_seconds=60)
    sid = vault.issue("tok", ttl_seconds=0.01)
    time.sleep(0.03)

    assert vault.resolve(sid) is None
    assert vault.active_count() == 0


def test_ttl_from_settings_falls_back_and_scales() -> None:
    assert ttl_seconds_from_settings(Settings(env="test", storage_backend="local")) == (
        8 * 3600
    )
    assert (
        ttl_seconds_from_settings(
            Settings(env="test", storage_backend="local", auth_session_hours=2)
        )
        == 2 * 3600
    )
