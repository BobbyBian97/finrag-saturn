"""口令哈希原语（等保三级口令强化）：PBKDF2-HMAC-SHA256 + 随机盐。

仅使用标准库；存储格式：``pbkdf2_sha256$<iterations>$<salt_b64>$<digest_b64>``。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 600_000
SALT_BYTES = 16
KEY_BYTES = 32


def _b64encode(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.b64decode(value, validate=True)


def hash_password(password: str, *, iterations: int = ITERATIONS) -> str:
    """生成带随机盐的口令哈希；迭代次数写入结果以便平滑升级。"""
    if not isinstance(password, str):
        raise TypeError("password 必须是字符串")
    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations, dklen=KEY_BYTES
    )
    return f"{ALGORITHM}${iterations}${_b64encode(salt)}${_b64encode(digest)}"


def verify_password(password: str, encoded: str | None) -> bool:
    """常量时间校验口令；畸形/空哈希一律返回 False（不抛异常）。"""
    if not isinstance(password, str) or not isinstance(encoded, str) or not encoded:
        return False
    try:
        algorithm, iterations_raw, salt_raw, digest_raw = encoded.split("$")
        if algorithm != ALGORITHM:
            return False
        iterations = int(iterations_raw)
        if iterations <= 0:
            return False
        salt = _b64decode(salt_raw)
        expected = _b64decode(digest_raw)
    except (ValueError, TypeError):
        return False
    if not salt or not expected:
        return False
    candidate = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations, dklen=len(expected)
    )
    return hmac.compare_digest(candidate, expected)
