"""口令哈希与复杂度策略（等保三级）：PBKDF2 往返、畸形输入与策略校验。"""
from __future__ import annotations

import pytest

from finrag_saturn.core.security.password_policy import (
    MIN_LENGTH,
    generate_temporary_password,
    validate_password,
)
from finrag_saturn.core.security.passwords import ALGORITHM, hash_password, verify_password


def test_hash_roundtrip_and_random_salt() -> None:
    first = hash_password("Str0ng-Passw0rd!")
    second = hash_password("Str0ng-Passw0rd!")
    assert first.startswith(f"{ALGORITHM}$600000$")
    assert first != second
    assert verify_password("Str0ng-Passw0rd!", first)
    assert verify_password("Str0ng-Passw0rd!", second)
    assert not verify_password("wrong-password", first)


@pytest.mark.parametrize(
    "encoded",
    [
        None,
        "",
        "plain-text",
        "pbkdf2_sha256$abc$c2FsdA==$ZGlnZXN0",
        "pbkdf2_sha256$600000$not-base64!$ZGlnZXN0",
        "pbkdf2_sha256$0$c2FsdA==$ZGlnZXN0",
        "md5$600000$c2FsdA==$ZGlnZXN0",
        "pbkdf2_sha256$600000$$",
    ],
)
def test_malformed_hashes_are_rejected(encoded) -> None:
    assert verify_password("anything", encoded) is False


def test_policy_accepts_strong_password() -> None:
    assert validate_password("Str0ng-Passw0rd!", "alice") == []


def test_policy_length_and_categories() -> None:
    assert any("长度" in error for error in validate_password("Sh0rt!", "alice"))
    assert any("3 类" in error for error in validate_password("abcdefghijkl", "alice"))
    assert any("3 类" in error for error in validate_password("Abcdefghijkl", "alice"))
    twelve = "Abcdefgh1234"
    assert len(twelve) == MIN_LENGTH
    assert validate_password(twelve, "alice") == []


def test_policy_rejects_username_and_weak_passwords() -> None:
    assert any("用户名" in error for error in validate_password("Alice-Str0ng-123", "alice"))
    weak = validate_password("password1234", "bob")
    assert any("常见" in error or "3 类" in error for error in weak)


def test_temporary_password_satisfies_policy() -> None:
    for _ in range(50):
        candidate = generate_temporary_password()
        assert len(candidate) >= MIN_LENGTH
        assert validate_password(candidate, "alice") == []
