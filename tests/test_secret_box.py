"""3a SecretBox：AES-256-GCM 密封器 + auth_service TOTP 密钥加密封装。

- 密封器本体：往返、随机 nonce、篡改/换钥 fail-closed、明文双读兼容；
- 服务层：有钥时 enroll 落库密文（enc:v1:）、登录/verify/disable 全流程
  透明可用、缺钥 dev 明文兼容、密钥错换 fail-closed（不静默当空值绕过
  二因素门）；
- 全部注入测试主密钥（不依赖 .env），SQLite + 注入时钟，绝不连 PG。
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone

import pytest

import finrag_saturn.services.auth_service as auth_service_module
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import SecretBoxError, TotpRequiredError
from finrag_saturn.core.security.audit import AuditAction
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.core.security.secret_box import (
    PREFIX,
    SecretBox,
    load_key,
    looks_encrypted,
)
from finrag_saturn.core.totp import DEFAULT_PERIOD, step_for, totp_at
from finrag_saturn.services.auth_service import AuthService
from finrag_saturn.types import User

PASSWORD = "Str0ng-Passw0rd!"
TEST_ENC_KEY = base64.b64encode(b"A" * 32).decode()
ALT_ENC_KEY = base64.b64encode(b"B" * 32).decode()  # 模拟「错钥」


# ---------------------------------------------------------------------------
# 密封器本体
# ---------------------------------------------------------------------------
def test_seal_unseal_roundtrip() -> None:
    box = SecretBox(load_key(TEST_ENC_KEY))
    plain = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    sealed = box.seal(plain)
    assert sealed.startswith(PREFIX)
    assert box.unseal(sealed) == plain


def test_seal_uses_random_nonce_same_plaintext_differs() -> None:
    box = SecretBox(load_key(TEST_ENC_KEY))
    first = box.seal("same-secret")
    second = box.seal("same-secret")
    assert first != second  # 随机 nonce
    assert box.unseal(first) == box.unseal(second) == "same-secret"


def test_unseal_plaintext_passthrough_dual_read() -> None:
    """双读兼容：无前缀旧明文原样返回（迁移前/回退态可用）。"""
    box = SecretBox(load_key(TEST_ENC_KEY))
    assert box.unseal("JBSWY3DPEHPK3PXP") == "JBSWY3DPEHPK3PXP"
    assert box.unseal("") == ""
    assert box.unseal("enc:v0:legacy") == "enc:v0:legacy"  # 未知前缀视为明文


def test_unseal_tampered_ciphertext_raises() -> None:
    box = SecretBox(load_key(TEST_ENC_KEY))
    sealed = box.seal("secret")
    # 篡改密文字节（base64 段内换一个字符）→ GCM 校验失败。
    tampered = sealed[:-6] + ("A" if sealed[-6] != "A" else "B") + sealed[-5:]
    with pytest.raises(SecretBoxError):
        box.unseal(tampered)


def test_unseal_with_wrong_key_raises() -> None:
    sealed = SecretBox(load_key(TEST_ENC_KEY)).seal("secret")
    other = SecretBox(load_key(ALT_ENC_KEY))
    with pytest.raises(SecretBoxError):
        other.unseal(sealed)


def test_unseal_malformed_blob_raises() -> None:
    box = SecretBox(load_key(TEST_ENC_KEY))
    # base64 损坏 / 密文长度非法（≤ nonce 12B）。
    with pytest.raises(SecretBoxError):
        box.unseal(PREFIX + "not!!valid!!base64!!!")
    with pytest.raises(SecretBoxError):
        box.unseal(PREFIX + base64.b64encode(b"short").decode())


def test_key_length_and_encoding_validated() -> None:
    with pytest.raises(SecretBoxError):
        SecretBox(b"too-short")
    with pytest.raises(SecretBoxError):
        SecretBox(b"L" * 33)
    with pytest.raises(SecretBoxError):
        load_key("not!!base64!!!")
    with pytest.raises(SecretBoxError):
        load_key(base64.b64encode(b"only-16-bytes").decode())
    assert len(load_key(TEST_ENC_KEY)) == 32


def test_looks_encrypted() -> None:
    assert looks_encrypted(SecretBox(load_key(TEST_ENC_KEY)).seal("x"))
    assert not looks_encrypted("JBSWY3DPEHPK3PXP")
    assert not looks_encrypted("")
    assert not looks_encrypted(None)  # type: ignore[arg-type]


def test_unicode_plaintext_roundtrip() -> None:
    box = SecretBox(load_key(TEST_ENC_KEY))
    plain = "密钥-🔐-多字节"
    assert box.unseal(box.seal(plain)) == plain


# ---------------------------------------------------------------------------
# auth_service：TOTP 密钥加密封装（enroll → 登录门 → disable 全流程）
# ---------------------------------------------------------------------------
class _Clock:
    def __init__(self, timestamp: float = 59.0) -> None:
        self.timestamp = timestamp

    def __call__(self) -> datetime:
        return datetime.fromtimestamp(self.timestamp, tz=timezone.utc)

    def advance_step(self, steps: int = 1) -> None:
        self.timestamp += steps * DEFAULT_PERIOD


@pytest.fixture()
def store(tmp_path) -> SqliteStore:
    db = SqliteStore(str(tmp_path / "totp-enc.db"))
    yield db
    db.close()


def _seed(store: SqliteStore, username: str) -> User:
    user = User(id=username, username=username, role="sysadmin")
    store.save_user(user)
    store.set_password(user.id, hash_password(PASSWORD))
    return user


def _make_service(
    store: SqliteStore,
    *,
    enc_key: str = "",
    clock: _Clock | None = None,
) -> AuthService:
    return AuthService(
        store,
        settings=Settings(totp_enable=True, totp_enc_key=enc_key),
        audit_logger=store,
        now=clock or _Clock(),
    )


def _login_and_enable(
    auth: AuthService, user: User, *, clock: _Clock
) -> str:
    secret, _url = auth.totp_enroll(user)
    step = step_for(clock.timestamp)
    auth.totp_verify(user, totp_at(secret, step))
    return secret


def test_enroll_stores_ciphertext_with_enc_key(store: SqliteStore) -> None:
    """有主密钥：落库值带 enc:v1: 前缀，otpauth 下发明文供绑定用户使用。"""
    clock = _Clock()
    auth = _make_service(store, enc_key=TEST_ENC_KEY, clock=clock)
    user = _seed(store, "admin")
    secret, url = auth.totp_enroll(user)
    stored = store.get_user_totp(user.id)["totp_secret"]
    assert looks_encrypted(stored)
    assert secret not in stored  # 明文绝不在库内
    assert f"secret={secret}" in url  # otpauth 按设计用明文（一次性下发）
    # 双向：服务层解密后与下发明文一致。
    assert auth._decrypt_totp_secret(stored) == secret


def test_full_flow_transparent_with_encryption(store: SqliteStore) -> None:
    """绑定 → 登录门 → 禁用全流程：加密对用户/上层完全透明。"""
    clock = _Clock(1_000_000 * DEFAULT_PERIOD)
    auth = _make_service(store, enc_key=TEST_ENC_KEY, clock=clock)
    user = _seed(store, "admin")

    secret = _login_and_enable(auth, user, clock=clock)
    assert store.get_user_totp(user.id)["totp_enabled"]

    # 登录：口令通过后要求动态码（totp_required）→ 正确码放行。
    with pytest.raises(TotpRequiredError):
        auth.login("admin", PASSWORD, totp_code=None)
    clock.advance_step()
    step = step_for(clock.timestamp)
    result = auth.login("admin", PASSWORD, totp_code=totp_at(secret, step))
    assert result.profile.user.username == "admin"

    # 禁用：有效码 → 清空 secret；库内不再有密文。
    clock.advance_step()
    step = step_for(clock.timestamp)
    auth.totp_disable(user, totp_at(secret, step))
    assert store.get_user_totp(user.id)["totp_secret"] is None


def test_dev_without_key_writes_plaintext_with_warning(
    store: SqliteStore, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """缺钥 dev/test：明文落库（兼容既有本地库）+ 一次性警告。"""
    import logging

    # 一次性警告的模块级去重标志跨文件共享（test_totp_api 的缺钥 enroll
    # 先跑会置 True），用例内重置保证与执行顺序无关；monkeypatch 结束后
    # 自动恢复原值，生产代码的套件间去重语义不受影响。
    monkeypatch.setattr(auth_service_module, "_PLAINTEXT_SECRET_WARNED", False)
    clock = _Clock()
    auth = _make_service(store, enc_key="", clock=clock)
    user = _seed(store, "admin")
    with caplog.at_level(logging.WARNING, logger="finrag"):
        secret, _ = auth.totp_enroll(user)
    stored = store.get_user_totp(user.id)["totp_secret"]
    assert stored == secret  # 明文兼容
    assert "FINRAG_TOTP_ENC_KEY" in caplog.text  # 警告一次
    # 二次 enroll 不再刷屏。
    caplog.clear()
    auth.totp_enroll(user)
    assert "FINRAG_TOTP_ENC_KEY" not in caplog.text


def test_decrypt_failure_fail_closed_not_bypass(store: SqliteStore) -> None:
    """密钥错换：fail-closed 抛 SecretBoxError（500），绝不静默当空值——
    静默会把已启用 TOTP 的账号误判为「未绑定」从而绕过二因素门。"""
    clock = _Clock(1_000_000 * DEFAULT_PERIOD)
    auth = _make_service(store, enc_key=TEST_ENC_KEY, clock=clock)
    user = _seed(store, "admin")
    _login_and_enable(auth, user, clock=clock)
    stored = store.get_user_totp(user.id)["totp_secret"] or ""

    # 模拟主密钥轮换后旧密文不可解：换另一个服务实例（错钥）。
    rogue = _make_service(store, enc_key=ALT_ENC_KEY, clock=clock)
    with pytest.raises(SecretBoxError):
        rogue.login("admin", PASSWORD, totp_code="123456")
    # 审计已记录，detail 不含密文/密钥原文。
    events = store.query(action=AuditAction.TOTP_SECRET_ERROR, limit=10)
    assert events
    assert "reason" in events[-1].detail
    assert stored not in str(events[-1].detail)

    # 原服务实例（持正确钥）不受影响：登录门照常工作。
    clock.advance_step()
    step = step_for(clock.timestamp)
    stored_secret = auth._decrypt_totp_secret(stored)
    auth.login("admin", PASSWORD, totp_code=totp_at(stored_secret, step))


def test_legacy_plaintext_row_dual_read(store: SqliteStore) -> None:
    """迁移前旧明文行：持钥服务直接可用（双读兼容）。"""
    clock = _Clock(1_000_000 * DEFAULT_PERIOD)
    auth = _make_service(store, enc_key=TEST_ENC_KEY, clock=clock)
    user = _seed(store, "admin")
    # 直接塞一行旧明文 + 已启用（模拟 t3t0002 未执行的库）。
    secret = "JBSWY3DPEHPK3PXP"
    store.set_user_totp_secret(user.id, secret)
    store.confirm_user_totp(
        user.id, confirmed_at="t0", last_step=step_for(clock.timestamp) - 1
    )
    step = step_for(clock.timestamp)
    result = auth.login("admin", PASSWORD, totp_code=totp_at(secret, step))
    assert result.profile.user.username == "admin"
