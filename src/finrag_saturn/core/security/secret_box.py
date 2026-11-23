"""应用层静态数据加密（3a）：AES-256-GCM（cryptography AESGCM）。

密文格式：``enc:v1:`` + base64( nonce(12B) ‖ ciphertext+GCM tag )；明文 UTF-8。

- 双读兼容：``unseal`` 遇到无前缀值视为旧明文（迁移前/回退态）原样返回，
  使 SQLite 本地库与未升级 PG 库在 Alembic 迁移前保持可用；
- 写入：持钥方一律 ``seal`` 密文；由调用方（auth_service）决定缺钥 dev 的
  明文兼容路径；
- fail-closed：base64 损坏、长度非法、GCM 校验失败（密钥不匹配/密文被
  篡改）一律抛 ``SecretBoxError``，绝不静默返回空值/半解密值；
- 本模块不落日志、不回显密钥/密文原文（异常消息为固定话术）。
"""
from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from finrag_saturn.core.exceptions import SecretBoxError

# 密文版本前缀；升版时新增 enc:v2: 并保留 v1 双读。
PREFIX = "enc:v1:"
NONCE_BYTES = 12
KEY_BYTES = 32  # AES-256


def looks_encrypted(value: str) -> bool:
    """是否为 SecretBox 密文格式（供迁移与状态判断，不解密）。"""
    return str(value or "").startswith(PREFIX)


def load_key(encoded: str) -> bytes:
    """解析 base64 主密钥（FINRAG_TOTP_ENC_KEY 的取值）→ 32 字节。

    非法 base64 或长度 ≠32 一律抛 ``SecretBoxError``（fail-closed），
    错误消息不含输入原文。
    """
    try:
        key = base64.b64decode(str(encoded or ""), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise SecretBoxError(f"主密钥不是合法 base64：{exc}") from exc
    if len(key) != KEY_BYTES:
        raise SecretBoxError(
            f"主密钥解码后必须为 {KEY_BYTES} 字节（生成：openssl rand -base64 32）"
        )
    return key


class SecretBox:
    """AES-256-GCM 单钥密封器（无状态、线程安全）。"""

    def __init__(self, key: bytes) -> None:
        if not isinstance(key, (bytes, bytearray)) or len(key) != KEY_BYTES:
            raise SecretBoxError(
                f"SecretBox 密钥必须为 {KEY_BYTES} 字节，当前 {len(key)} 字节"
            )
        self._aead = AESGCM(bytes(key))

    def seal(self, plain: str) -> str:
        """明文 → ``enc:v1:`` 密文；随机 nonce，同明文两次落库值不同。"""
        nonce = os.urandom(NONCE_BYTES)
        ciphertext = self._aead.encrypt(nonce, str(plain).encode("utf-8"), None)
        return PREFIX + base64.b64encode(nonce + ciphertext).decode("ascii")

    def unseal(self, stored: str) -> str:
        """双读兼容解密：无前缀旧明文原样返回；密文损坏/密钥不匹配抛错。"""
        value = str(stored or "")
        if not looks_encrypted(value):
            return value
        try:
            blob = base64.b64decode(value[len(PREFIX):], validate=True)
        except (ValueError, binascii.Error) as exc:
            raise SecretBoxError("密文 base64 非法（无法解密，fail-closed）") from exc
        if len(blob) <= NONCE_BYTES:
            raise SecretBoxError("密文长度非法（无法解密，fail-closed）")
        nonce, ciphertext = blob[:NONCE_BYTES], blob[NONCE_BYTES:]
        try:
            plain = self._aead.decrypt(nonce, ciphertext, None)
        except InvalidTag as exc:
            raise SecretBoxError(
                "解密失败：主密钥不匹配或密文已损坏（fail-closed）"
            ) from exc
        try:
            return plain.decode("utf-8")
        except UnicodeDecodeError as exc:  # noqa: PERF203 - 明文按 UTF-8 封装
            raise SecretBoxError("解密后明文非 UTF-8（无法解密，fail-closed）") from exc
