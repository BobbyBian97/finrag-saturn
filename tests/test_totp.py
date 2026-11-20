"""TOTP 双因素（T3）：RFC 6238 核心算法 + SQLite 存储 + 服务层全流程。

全部用例仅使用 tmp_path SQLite / 注入时钟，绝不连接生产 PG。
RFC 6238 附录 B SHA1 向量按 8 位断言（规范口径），另测 6 位截断。
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone

import pytest

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    TotpInvalidError,
    TotpRequiredError,
    ValidationError,
)
from finrag_saturn.core.security.audit import AuditAction
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.core.totp import (
    DEFAULT_PERIOD,
    decode_secret,
    generate_secret,
    hotp,
    otpauth_url,
    step_for,
    totp_at,
    verify_totp,
)
from finrag_saturn.services.auth_service import (
    LOGIN_ERROR_MESSAGE,
    TOTP_ROLES,
    AuthService,
)
from finrag_saturn.types import User

PASSWORD = "Str0ng-Passw0rd!"

# RFC 6238 附录 B：SHA1 密钥 "12345678901234567890"（ASCII 20 字节）。
_RFC_SECRET_B32 = base64.b32encode(b"12345678901234567890").decode().rstrip("=")

# RFC 6238 附录 B SHA1 八位向量；(unix 时间, 期望 8 位码)。
_RFC_VECTORS = (
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
)


# ---------------------------------------------------------------------------
# 核心算法（RFC 4226 / RFC 6238）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("timestamp", "expected"), _RFC_VECTORS)
def test_rfc6238_appendix_b_sha1_vectors(timestamp: int, expected: str) -> None:
    step = step_for(timestamp)
    assert totp_at(_RFC_SECRET_B32, step, digits=8) == expected
    # 管理端实际使用 6 位：截断关系 = 8 位向量的末 6 位。
    assert totp_at(_RFC_SECRET_B32, step, digits=6) == expected[-6:]


def test_rfc4226_hotp_first_vector() -> None:
    # RFC 4226 附录 D：计数器 0 → 755224。
    assert hotp(b"12345678901234567890", 0, digits=6) == "755224"


def test_step_for_is_pure_floor_division() -> None:
    assert step_for(0) == 0
    assert step_for(29) == 0
    assert step_for(30) == 1
    assert step_for(59) == 1
    with pytest.raises(ValueError):
        step_for(0, period=0)


def test_verify_accepts_current_and_neighbor_steps() -> None:
    secret = generate_secret()
    step = 1_000_000
    code = totp_at(secret, step)
    assert verify_totp(secret, code, step=step) == step
    # ±1 步容忍：返回实际匹配步（供锚点推进）。
    assert verify_totp(secret, code, step=step + 1) == step
    assert verify_totp(secret, code, step=step - 1) == step


def test_verify_rejects_two_steps_away_and_wrong_digits() -> None:
    secret = generate_secret()
    step = 1_000_000
    code = totp_at(secret, step)
    assert verify_totp(secret, code, step=step + 2) is None
    assert verify_totp(secret, code, step=step - 2) is None
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    assert verify_totp(secret, wrong, step=step) is None
    # 位数不符 / 非数字一律拒绝。
    assert verify_totp(secret, "12345", step=step) is None
    assert verify_totp(secret, "1234567", step=step) is None
    assert verify_totp(secret, "abcdef", step=step) is None


def test_verify_tolerates_grouping_whitespace() -> None:
    secret = generate_secret()
    code = totp_at(secret, 500)
    assert verify_totp(secret, f"{code[:3]} {code[3:]}", step=500) == 500


# ---------------------------------------------------------------------------
# R4 复测修复：Unicode 数字绝不抛异常（曾致 /auth/login、/totp/verify|disable
# 裸 500——_normalize_code 保留 Unicode-Nd 数字、len==digits 守卫放行，
# hmac.compare_digest 对非 ASCII 抛 TypeError）。
# ---------------------------------------------------------------------------
_SUPERSCRIPT = {
    0: 0x2070, 1: 0x00B9, 2: 0x00B2, 3: 0x00B3,
    4: 0x2074, 5: 0x2075, 6: 0x2076, 7: 0x2077, 8: 0x2078, 9: 0x2079,
}


def _shift_digits(code: str, base: int) -> str:
    """把 ASCII 数字码平移到 Unicode-Nd 同形数字（全角 0xFF10 等）。"""
    return "".join(chr(base + int(d)) for d in code)


@pytest.mark.parametrize("base", [0xFF10, 0x0660, 0x0966, 0x2080])
def test_verify_unicode_digits_are_invalid_not_exceptions(base: int) -> None:
    secret = generate_secret()
    step = 1_000_000
    # 「正确码」的 Unicode-Nd 同形写法（全角/阿拉伯-印度/天城文/下标）：
    # 一律按无效码返回 None，绝不进入 compare_digest。
    shifted = _shift_digits(totp_at(secret, step), base)
    assert verify_totp(secret, shifted, step=step) is None


def test_verify_superscript_mixed_and_emoji_inputs() -> None:
    secret = generate_secret()
    step = 1_000_000
    real = totp_at(secret, step)

    superscript = "".join(chr(_SUPERSCRIPT[int(d)]) for d in real)
    assert verify_totp(secret, superscript, step=step) is None
    # ASCII 与全角混排：只要含非 ASCII 数字即无效。
    mixed = real[0] + _shift_digits(real, 0xFF10)[1:]
    assert verify_totp(secret, mixed, step=step) is None
    # 纯 ASCII 且正确的码不受影响（回归保护）。
    assert verify_totp(secret, real, step=step) == step
    # emoji 属非数字分组符：剥离后剩正确 ASCII 码 → 照常校验通过
    # （与空白/连字符容错同一设计；安全性质不变：仍需持有真码）。
    assert verify_totp(secret, "\U0001F600" + real, step=step) == step


@pytest.mark.parametrize("fill", ["1", "１", "x", " "])
def test_verify_overlong_input_short_circuits(fill: str) -> None:
    """超长输入（1e6 字符）按无效码短路返回，不抛异常、不做 O(n) 清洗。"""
    secret = generate_secret()
    assert verify_totp(secret, fill * 10**6, step=1_000_000) is None


def test_login_totp_gate_rejects_unicode_code_without_raising(
    store: SqliteStore,
) -> None:
    """登录门收到全角/Unicode 数字码：401 语义（TotpInvalidError）且计入
    失败计数，绝不向上抛 TypeError。"""
    clock = _Clock(59.0)
    auth = _make_service(store, clock=clock)
    user = _seed(store, "admin", "sysadmin")
    secret, _url = auth.totp_enroll(user)
    auth.totp_verify(user, totp_at(secret, step_for(clock.timestamp)))

    step = step_for(clock.timestamp)
    for code in (
        _shift_digits(totp_at(secret, step), 0xFF10),  # 全角正确码同形
        _shift_digits(totp_at(secret, step), 0x0660),  # 阿拉伯-印度
        "1" * 10**6,  # 超长
    ):
        with pytest.raises(TotpInvalidError):
            auth.login("admin", PASSWORD, totp_code=code)
    assert store.get_user_security("admin")["failed_attempts"] == 3


def test_verify_replay_anchor_semantics() -> None:
    secret = generate_secret()
    step = 2_000_000
    code = totp_at(secret, step)
    # 首次接受并记录锚点。
    assert verify_totp(secret, code, step=step, last_step=None) == step
    # 同一窗口重复提交 → 被锚点拒绝。
    assert verify_totp(secret, code, step=step, last_step=step) is None
    # 下一窗口重放同一码：候选步被锚点过滤。
    assert verify_totp(secret, code, step=step + 1, last_step=step) is None
    # 新码（锚点之后）正常接受。
    assert verify_totp(secret, totp_at(secret, step + 1), step=step + 1, last_step=step) == (
        step + 1
    )


def test_verify_prefers_highest_matched_step() -> None:
    """同码命中相邻多步时记录最高步：把同码跨窗口二次命中压到最小。"""
    secret = generate_secret()
    for step in range(100_000, 200_000):
        neighbor = totp_at(secret, step + 1)
        if neighbor == totp_at(secret, step):
            assert verify_totp(secret, neighbor, step=step, last_step=step - 1) == (
                step + 1
            )
            return
    pytest.skip("未找到相邻步同码样本（概率极低）")


def test_generate_secret_shape_and_randomness() -> None:
    first = generate_secret()
    second = generate_secret()
    assert len(decode_secret(first)) == 20  # 160 bit，与 SHA1 摘要等长
    assert first != second
    assert "=" not in first and first.isupper()
    with pytest.raises(ValueError):
        generate_secret(secret_bytes=8)


def test_decode_secret_tolerates_case_and_padding() -> None:
    assert decode_secret(_RFC_SECRET_B32.lower()) == b"12345678901234567890"
    assert decode_secret(" " + _RFC_SECRET_B32[:4] + " ") == b"12"
    with pytest.raises(ValueError):
        decode_secret("")
    with pytest.raises(ValueError):
        decode_secret("   ")


def test_otpauth_url_format() -> None:
    url = otpauth_url("SECRET234", account="alice@example.com", issuer="FinRAG-Saturn")
    assert url.startswith("otpauth://totp/FinRAG-Saturn:alice%40example.com?")
    assert "secret=SECRET234" in url
    assert "issuer=FinRAG-Saturn" in url
    assert "algorithm=SHA1" in url
    assert "digits=6" in url
    assert "period=30" in url


# ---------------------------------------------------------------------------
# SQLite 存储：TOTP 字段生命周期
# ---------------------------------------------------------------------------
@pytest.fixture()
def store(tmp_path) -> SqliteStore:
    db = SqliteStore(str(tmp_path / "totp.db"))
    yield db
    db.close()


def test_store_totp_lifecycle_and_replay_anchor(store: SqliteStore) -> None:
    store.save_user(User(id="u1", username="admin", role="sysadmin"))
    assert store.get_user_totp("u1") == {
        "totp_secret": None,
        "totp_enabled": False,
        "totp_confirmed_at": None,
        "totp_last_step": None,
    }
    assert store.get_user_totp("ghost") is None

    store.set_user_totp_secret("u1", "KRSXG5CT")
    state = store.get_user_totp("u1")
    assert state["totp_secret"] == "KRSXG5CT" and not state["totp_enabled"]
    assert state["totp_confirmed_at"] is None and state["totp_last_step"] is None

    # 同一步只允许确认一次（防并发重放）。
    assert store.confirm_user_totp("u1", confirmed_at="t0", last_step=100) is True
    assert store.confirm_user_totp("u1", confirmed_at="t1", last_step=100) is False
    assert store.confirm_user_totp("u1", confirmed_at="t2", last_step=99) is False
    state = store.get_user_totp("u1")
    assert state["totp_enabled"] and state["totp_confirmed_at"] == "t0"
    assert state["totp_last_step"] == 100

    # 锚点单调：只升不降。
    assert store.advance_totp_last_step("u1", 101) is True
    assert store.advance_totp_last_step("u1", 101) is False
    assert store.advance_totp_last_step("u1", 50) is False
    assert store.get_user_totp("u1")["totp_last_step"] == 101

    store.disable_user_totp("u1")
    assert store.get_user_totp("u1") == {
        "totp_secret": None,
        "totp_enabled": False,
        "totp_confirmed_at": None,
        "totp_last_step": None,
    }

    with pytest.raises(Exception):
        store.set_user_totp_secret("ghost", "x")
    with pytest.raises(Exception):
        store.disable_user_totp("ghost")


def test_store_totp_schema_compatible_with_legacy_db(tmp_path) -> None:
    """老库（无 TOTP 列）打开时幂等补列，原数据不受影响。"""
    import sqlite3

    path = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, "
        "dept TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT '', "
        "disabled INTEGER NOT NULL DEFAULT 0, password_hash TEXT NOT NULL DEFAULT '', "
        "password_changed_at TEXT, must_change_password INTEGER NOT NULL DEFAULT 0, "
        "failed_attempts INTEGER NOT NULL DEFAULT 0, locked_until TEXT, last_login_at TEXT)"
    )
    conn.execute("INSERT INTO users (id, username, role) VALUES ('u9', 'old', 'sysadmin')")
    conn.commit()
    conn.close()

    db = SqliteStore(path)
    try:
        assert db.get_user_totp("u9")["totp_last_step"] is None
        db.set_user_totp_secret("u9", "KRSXG5CT")
        assert db.get_user_totp("u9")["totp_secret"] == "KRSXG5CT"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 服务层：enroll / verify / disable / 登录门 / 重放 / 锁定（注入时钟）
# ---------------------------------------------------------------------------
class _Clock:
    """可推进的注入时钟：服务层全部步计数由它决定。"""

    def __init__(self, timestamp: float = 59.0) -> None:
        self.timestamp = timestamp

    def __call__(self) -> datetime:
        return datetime.fromtimestamp(self.timestamp, tz=timezone.utc)

    def advance_step(self, steps: int = 1) -> None:
        self.timestamp += steps * DEFAULT_PERIOD


def _seed(store: SqliteStore, username: str, role: str) -> User:
    user = User(id=username, username=username, role=role)
    store.save_user(user)
    store.set_password(user.id, hash_password(PASSWORD))
    return user


def _make_service(
    store: SqliteStore, *, totp_enable: bool = True, clock: _Clock | None = None,
    max_failures: int = 5,
) -> AuthService:
    settings = Settings(
        totp_enable=totp_enable,
        auth_max_failures=max_failures,
        auth_lock_minutes=30,
    )
    return AuthService(
        store,
        settings=settings,
        audit_logger=store,
        now=clock or _Clock(),
    )


def _enable_totp(auth: AuthService, user: User, secret: str, *, step: int) -> None:
    auth.store.set_user_totp_secret(user.id, secret)
    assert auth.store.confirm_user_totp(
        user.id, confirmed_at="2026-11-20T00:00:00+00:00", last_step=step - 2
    )


def _wrong_code(secret: str, step: int) -> str:
    """与真码必然不同的 6 位错码（+1 环回）。"""
    return f"{(int(totp_at(secret, step)) + 1) % 10**6:06d}"


def test_enroll_verify_flow_with_status(store: SqliteStore) -> None:
    clock = _Clock(59.0)
    auth = _make_service(store, clock=clock)
    user = _seed(store, "admin", "sysadmin")

    secret, url = auth.totp_enroll(user)
    assert secret and url.startswith("otpauth://totp/")
    assert auth.totp_status(user).pending and not auth.totp_status(user).enabled

    # 未生成密钥的账号直接 verify → 400；错码 → 401（TotpInvalidError）。
    other = _seed(store, "sec1", "secadmin")
    with pytest.raises(ValidationError):
        auth.totp_verify(other, "123456")
    step = step_for(clock.timestamp)
    with pytest.raises(TotpInvalidError):
        auth.totp_verify(user, _wrong_code(secret, step))
    with pytest.raises(TotpInvalidError):
        auth.totp_verify(user, totp_at(secret, step + 2))  # ±2 步拒绝
    auth.totp_verify(user, totp_at(secret, step))  # 当前步启用
    status = auth.totp_status(user)
    assert status.enabled and not status.pending and status.confirmed_at

    # 已启用：重复 enroll 需先 disable；重复 verify 幂等要求新码。
    with pytest.raises(ConflictError):
        auth.totp_enroll(user)
    with pytest.raises(TotpInvalidError):
        auth.totp_verify(user, totp_at(secret, step))  # 同码已被消费
    clock.advance_step()
    auth.totp_verify(user, totp_at(secret, step_for(clock.timestamp)))
    assert store.get_user_totp(user.id)["totp_last_step"] == step_for(
        clock.timestamp
    )


def test_login_totp_three_branches_and_replay(store: SqliteStore) -> None:
    clock = _Clock(59.0)
    auth = _make_service(store, clock=clock)
    user = _seed(store, "admin", "sysadmin")
    secret, _url = auth.totp_enroll(user)
    step = step_for(clock.timestamp)
    auth.totp_verify(user, totp_at(secret, step))

    # 未启用前，登录不受影响（口令即可）——先验证这一点。
    _seed(store, "sec1", "secadmin")
    result = auth.login("sec1", PASSWORD)
    assert result.profile.user.username == "sec1"

    # 三分支：缺码 / 错码 / 对码。
    with pytest.raises(TotpRequiredError):
        auth.login("admin", PASSWORD)
    with pytest.raises(TotpInvalidError):
        auth.login("admin", PASSWORD, totp_code=_wrong_code(secret, step))
    assert store.get_user_security("admin")["failed_attempts"] == 1

    clock.advance_step()
    next_step = step_for(clock.timestamp)
    code = totp_at(secret, next_step)
    result = auth.login("admin", PASSWORD, totp_code=code)
    assert result.profile.user.username == "admin"
    assert store.get_user_security("admin")["failed_attempts"] == 0

    # 重放：同码再试（时钟仍在同一步）→ 拒绝并计入失败。
    with pytest.raises(TotpInvalidError):
        auth.login("admin", PASSWORD, totp_code=code)
    assert store.get_user_security("admin")["failed_attempts"] == 1
    reasons = {
        event.detail.get("reason")
        for event in store.query(action=AuditAction.LOGIN_FAILED, limit=50)
    }
    assert reasons >= {"bad_totp", "totp_replay"}


def test_login_accepts_neighbor_step_and_records_matched_step(
    store: SqliteStore,
) -> None:
    clock = _Clock(59.0)
    auth = _make_service(store, clock=clock)
    user = _seed(store, "admin", "sysadmin")
    secret, _url = auth.totp_enroll(user)
    step = step_for(clock.timestamp)
    # 直接经库启用并把锚点放在 step-2：验证相邻步容忍与锚点记录语义。
    _enable_totp(auth, user, secret, step=step)
    # “前一步”的码（±1 容忍）：锚点推进到实际匹配的旧步。
    auth.login("admin", PASSWORD, totp_code=totp_at(secret, step - 1))
    assert store.get_user_totp(user.id)["totp_last_step"] == step - 1
    # “后一步”的码：锚点推进到该未来步。
    auth.login("admin", PASSWORD, totp_code=totp_at(secret, step + 1))
    assert store.get_user_totp(user.id)["totp_last_step"] == step + 1


def test_totp_disable_requires_fresh_code(store: SqliteStore) -> None:
    clock = _Clock(59.0)
    auth = _make_service(store, clock=clock)
    user = _seed(store, "admin", "sysadmin")
    secret, _url = auth.totp_enroll(user)
    step = step_for(clock.timestamp)
    auth.totp_verify(user, totp_at(secret, step))

    with pytest.raises(ConflictError):
        auth.totp_disable(_seed(store, "sec1", "secadmin"), totp_at(secret, step))
    with pytest.raises(TotpInvalidError):
        auth.totp_disable(user, totp_at(secret, step))  # 已消费 → 重放
    clock.advance_step()
    auth.totp_disable(user, totp_at(secret, step_for(clock.timestamp)))
    assert store.get_user_totp(user.id)["totp_secret"] is None
    assert not auth.totp_status(user).enabled and not auth.totp_status(user).pending
    # 禁用后登录回到单因素。
    assert auth.login("admin", PASSWORD).profile.user.username == "admin"


def test_totp_gate_flag_off_keeps_login_unchanged(store: SqliteStore) -> None:
    clock = _Clock(59.0)
    auth = _make_service(store, totp_enable=False, clock=clock)
    user = _seed(store, "admin", "sysadmin")
    step = step_for(clock.timestamp)
    # 直接经库启用（模拟灰度前存量）：开关关闭时登录门完全旁路。
    _enable_totp(auth, user, generate_secret(), step=step)
    with pytest.raises(NotFoundError):
        auth.totp_enroll(user)  # 管理端方法 404 语义
    result = auth.login("admin", PASSWORD)
    assert result.profile.user.username == "admin"
    assert store.get_user_totp(user.id)["totp_last_step"] == step - 2


def test_totp_role_gate_for_non_privileged(store: SqliteStore) -> None:
    clock = _Clock(59.0)
    auth = _make_service(store, clock=clock)
    auditor = _seed(store, "aud1", "auditor")
    assert "auditor" not in TOTP_ROLES and TOTP_ROLES == {"sysadmin", "secadmin"}
    with pytest.raises(PermissionDeniedError):
        auth.totp_enroll(auditor)
    with pytest.raises(PermissionDeniedError):
        auth.totp_verify(auditor, "123456")
    with pytest.raises(PermissionDeniedError):
        auth.totp_disable(auditor, "123456")


def test_bad_totp_counts_toward_lockout(store: SqliteStore) -> None:
    clock = _Clock(59.0)
    auth = _make_service(store, clock=clock, max_failures=3)
    user = _seed(store, "admin", "sysadmin")
    secret, _url = auth.totp_enroll(user)
    auth.totp_verify(user, totp_at(secret, step_for(clock.timestamp)))

    for _ in range(3):
        with pytest.raises(TotpInvalidError):
            auth.login(
                "admin",
                PASSWORD,
                totp_code=_wrong_code(secret, step_for(clock.timestamp)),
            )
    assert store.get_user_security("admin")["locked_until"] is not None
    # 锁定后即使码正确也按既有锁定语义拒绝（统一 401 文案）。
    clock.advance_step()
    with pytest.raises(AuthenticationError) as exc_info:
        auth.login(
            "admin",
            PASSWORD,
            totp_code=totp_at(secret, step_for(clock.timestamp)),
        )
    assert str(exc_info.value) == LOGIN_ERROR_MESSAGE
    assert store.query(action=AuditAction.ACCOUNT_LOCKED, limit=10)


def test_totp_manage_failures_count_toward_lockout_and_reset_on_success(
    store: SqliteStore,
) -> None:
    """R4 复测修复：verify/disable 失败此前不计锁定，持会话者可盲试。

    现与登录门同一阈值：失败累计、成功清零（正常用户偶尔输错不累积）、
    达阈值即锁定并吊销全部会话 + ACCOUNT_LOCKED 审计。
    """
    clock = _Clock(59.0)
    auth = _make_service(store, clock=clock, max_failures=3)
    user = _seed(store, "admin", "sysadmin")
    secret, _url = auth.totp_enroll(user)
    step = step_for(clock.timestamp)

    # 绑定阶段（pending）连错两次 verify：计入失败计数。
    for _ in range(2):
        with pytest.raises(TotpInvalidError):
            auth.totp_verify(user, _wrong_code(secret, step))
    assert store.get_user_security("admin")["failed_attempts"] == 2
    assert store.get_user_security("admin")["locked_until"] is None

    # 对码 verify 成功：计数清零（成功清零语义）。
    auth.totp_verify(user, totp_at(secret, step))
    assert store.get_user_security("admin")["failed_attempts"] == 0
    assert auth.totp_status(user).enabled

    # disable 错一次 → 计 1；对码成功 → 清零并解绑。
    with pytest.raises(TotpInvalidError):
        auth.totp_disable(user, _wrong_code(secret, step))
    assert store.get_user_security("admin")["failed_attempts"] == 1
    clock.advance_step()
    next_step = step_for(clock.timestamp)
    auth.totp_disable(user, totp_at(secret, next_step))
    assert store.get_user_security("admin")["failed_attempts"] == 0
    assert not auth.totp_status(user).enabled

    # 重新绑定启用后，连续 3 次错码 disable → 锁定 + ACCOUNT_LOCKED 审计，
    # 且审计 detail 不含 secret。
    secret2, _url2 = auth.totp_enroll(user)
    auth.totp_verify(user, totp_at(secret2, step_for(clock.timestamp)))
    assert store.get_user_security("admin")["failed_attempts"] == 0
    for _ in range(3):
        with pytest.raises(TotpInvalidError):
            auth.totp_disable(user, _wrong_code(secret2, step_for(clock.timestamp)))
    security = store.get_user_security("admin")
    assert security["locked_until"] is not None
    assert store.query(action=AuditAction.ACCOUNT_LOCKED, limit=10)
    failed_events = [
        event
        for event in store.query(action=AuditAction.TOTP_DISABLE, limit=20)
        if event.outcome == "failed"
    ]
    assert failed_events, "TOTP_DISABLE 失败事件应留痕"
    assert any(event.detail.get("failed_attempts") for event in failed_events)
    for event in failed_events:
        assert secret2 not in repr(event.detail)


def test_totp_wrong_password_keeps_uniform_error(store: SqliteStore) -> None:
    clock = _Clock(59.0)
    auth = _make_service(store, clock=clock)
    user = _seed(store, "admin", "sysadmin")
    secret, _url = auth.totp_enroll(user)
    auth.totp_verify(user, totp_at(secret, step_for(clock.timestamp)))
    # 口令错误优先于 TOTP：统一 401 文案，不泄露 TOTP 状态。
    with pytest.raises(AuthenticationError) as exc_info:
        auth.login("admin", "Wr0ng-Passw0rd!", totp_code="123456")
    assert str(exc_info.value) == LOGIN_ERROR_MESSAGE


def test_audit_details_never_contain_secret(store: SqliteStore) -> None:
    clock = _Clock(59.0)
    auth = _make_service(store, clock=clock)
    user = _seed(store, "admin", "sysadmin")
    secret, url = auth.totp_enroll(user)
    with pytest.raises(TotpInvalidError):
        auth.totp_verify(user, "000000")
    auth.totp_verify(user, totp_at(secret, step_for(clock.timestamp)))
    events = store.query(limit=100)
    for event in events:
        blob = repr(event.detail)
        assert secret not in blob and url not in blob
    actions = {event.action for event in events}
    assert {AuditAction.TOTP_ENROLL, AuditAction.TOTP_ENABLE} <= actions
