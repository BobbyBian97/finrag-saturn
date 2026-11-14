"""口令复杂度策略（等保三级）：长度、字符类别、用户名与弱口令检查。"""
from __future__ import annotations

import secrets
import string

MIN_LENGTH = 12
MIN_CATEGORIES = 3

_UPPER = string.ascii_uppercase
_LOWER = string.ascii_lowercase
_DIGITS = string.digits
_SPECIAL = "!@#$%^&*()-_=+[]{}:,.?"

# 常见弱口令（小写比较）；不含用户名场景由 validate_password 单独判断。
_WEAK_PASSWORDS = frozenset(
    {
        "123456789012",
        "1234567890123",
        "1234567890ab",
        "password1234",
        "password12345",
        "password!123",
        "qwertyuiop12",
        "qwerty123456",
        "admin1234567",
        "admin12345678",
        "abc123456789",
        "iloveyou1234",
        "welcome12345",
        "changeme1234",
        "passw0rdpassw0rd",
        "letmein123456",
        "p@ssw0rd1234",
        "a12345678901",
    }
)


def _categories(password: str) -> set[str]:
    found: set[str] = set()
    for char in password:
        if char in _UPPER:
            found.add("upper")
        elif char in _LOWER:
            found.add("lower")
        elif char in _DIGITS:
            found.add("digit")
        else:
            found.add("special")
    return found


def validate_password(password: str, username: str = "") -> list[str]:
    """返回全部不合规原因；空列表表示通过。"""
    errors: list[str] = []
    if not isinstance(password, str) or len(password) < MIN_LENGTH:
        errors.append(f"密码长度不能少于 {MIN_LENGTH} 位")
    if isinstance(password, str):
        if len(_categories(password)) < MIN_CATEGORIES:
            errors.append("密码须包含大写字母、小写字母、数字、特殊字符中的至少 3 类")
        if username and username.strip() and username.strip().lower() in password.lower():
            errors.append("密码不能包含用户名")
        if password.lower() in _WEAK_PASSWORDS:
            errors.append("密码过于常见，请更换为更强的密码")
    return errors


def generate_temporary_password(length: int = 16) -> str:
    """生成满足复杂度策略的临时密码（调用方仍需校验用户名包含）。"""
    pools = (_UPPER, _LOWER, _DIGITS, _SPECIAL)
    chars = [secrets.choice(pool) for pool in pools]
    all_chars = _UPPER + _LOWER + _DIGITS + _SPECIAL
    chars.extend(secrets.choice(all_chars) for _ in range(max(length - len(chars), 0)))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)
