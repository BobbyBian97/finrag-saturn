"""RFC 6238 TOTP 双因素核心算法（T3，仅标准库：hmac/hashlib/base64/secrets/struct）。

- HOTP（RFC 4226）：8 字节大端计数器 + HMAC-SHA1 + 动态截断；
- TOTP（RFC 6238）：HMAC-SHA1、30s 步长、T0=0；管理端使用 6 位码；
- 校验容忍 ±1 步（默认 ``DRIFT_STEPS=1``），±2 步及更远一律拒绝；
- 重放防护由存储层 ``totp_last_step`` 锚点承担（本模块只做纯计算）：
  调用方传入 ``last_step`` 后，仅接受严格大于锚点的 step，并返回实际
  匹配的 step 供锚点单调推进；同一步的码只能被消费一次。

本模块不接触网络/数据库/时钟副作用（``step_for`` 为纯函数），便于用
RFC 6238 附录 B 的固定测试向量做确定性断言。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
from urllib.parse import quote

# RFC 6238 §5.1 推荐参数：SHA1、6 位、30 秒；附录 B 向量为 8 位（测试用）。
DEFAULT_DIGITS = 6
DEFAULT_PERIOD = 30
DEFAULT_DRIFT_STEPS = 1
# RFC 4226 §4：SHA1 摘要 20 字节；密钥长度与摘要等长（160 bit）。
SECRET_BYTES = 20


def hotp(secret: bytes, counter: int, *, digits: int = DEFAULT_DIGITS) -> str:
    """RFC 4226 HOTP：动态截断后取 10^digits 模，左侧补零。"""
    digest = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{value % (10**digits):0{digits}d}"


def decode_secret(secret_b32: str) -> bytes:
    """解析 base32 密钥：容忍空白/小写/缺省 padding（与验证器 App 兼容）。"""
    cleaned = "".join(str(secret_b32 or "").split()).upper()
    if not cleaned:
        raise ValueError("TOTP 密钥为空")
    padded = cleaned + "=" * (-len(cleaned) % 8)
    return base64.b32decode(padded, casefold=True)


def step_for(timestamp: float, *, period: int = DEFAULT_PERIOD) -> int:
    """Unix 时间戳 → 步计数器（T0=0）。纯函数，测试可注入任意时刻。"""
    if period <= 0:
        raise ValueError("TOTP 步长必须为正数（秒）")
    return int(timestamp // period)


def totp_at(secret_b32: str, step: int, *, digits: int = DEFAULT_DIGITS) -> str:
    """指定步计数器的 TOTP 码（供测试与 UI 演示，不参与校验分支）。"""
    return hotp(decode_secret(secret_b32), step, digits=digits)


# 只接受 ASCII 0-9：str.isdigit() 对全角（１２３）、阿拉伯-印度（١٢٣）、
# 上标（²）等 Unicode-Nd/No 数字同样返回 True，而 hmac.compare_digest
# 对非 ASCII 字符串会抛 TypeError（曾让 /auth/login 与 /totp/verify|disable
# 裸 500）。任何非 ASCII 数字一律按无效码处理，绝不进入比较分支。
_ASCII_DIGITS = frozenset("0123456789")
# 输入长度防御上限：6 位码含空白/连字符分组远低于此；超长报文先短路，
# 不做 O(n) 清洗（1e6 字符量级也只付一次 len() 的代价）。
CODE_INPUT_MAX_CHARS = 64


def _normalize_code(code: str) -> str:
    """容错输入：去掉空白与连字符（验证器 App 复制常见分组符）。

    仅保留 ASCII ``0-9``；全角/Unicode-Nd 数字、上下标、emoji 等全部丢弃，
    由此产生的空串/位数不符由 ``verify_totp`` 统一按无效码返回 None，
    任何输入都不会抛异常。
    """
    raw = str(code or "")
    if len(raw) > CODE_INPUT_MAX_CHARS:
        return ""
    return "".join(ch for ch in raw if ch in _ASCII_DIGITS)


def verify_totp(
    secret_b32: str,
    code: str,
    *,
    step: int,
    last_step: int | None = None,
    drift_steps: int = DEFAULT_DRIFT_STEPS,
    digits: int = DEFAULT_DIGITS,
) -> int | None:
    """校验 6 位码，返回**实际匹配的步计数器**；不匹配返回 None。

    - 候选窗口 [step - drift, step + drift]，默认 ±1 步；
    - ``last_step`` 为重放锚点：候选 step 必须严格大于锚点才接受；
    - 候选按 step 降序探测并返回首个命中（记录最高的匹配步，把同一
      物理码在相邻窗口的二次命中压到最小）；
    - 比较使用 ``hmac.compare_digest``，恒时防时序侧信道。
    """
    normalized = _normalize_code(code)
    # 归一化后只可能是 ASCII 0-9 串；isdigit 为双保险（恒真但零成本）。
    if len(normalized) != digits or not normalized.isdigit():
        return None
    key = decode_secret(secret_b32)
    for candidate in range(step + drift_steps, step - drift_steps - 1, -1):
        if candidate < 0:
            continue
        if last_step is not None and candidate <= last_step:
            continue
        expected = hotp(key, candidate, digits=digits)
        if hmac.compare_digest(expected, normalized):
            return candidate
    return None


def generate_secret(*, secret_bytes: int = SECRET_BYTES) -> str:
    """生成 base32（无 padding）随机密钥；20 字节 = 160 bit 与 SHA1 等长。"""
    if secret_bytes < 10:  # 下限防御：不低于 80 bit，禁止弱密钥进入库。
        raise ValueError("TOTP 密钥长度不得低于 10 字节")
    return base64.b32encode(secrets.token_bytes(secret_bytes)).decode("ascii").rstrip("=")


def otpauth_url(
    secret_b32: str,
    *,
    account: str,
    issuer: str,
    digits: int = DEFAULT_DIGITS,
    period: int = DEFAULT_PERIOD,
) -> str:
    """Google Authenticator key-uri（otpauth://totp/Issuer:account?...）。

    label 与参数按规范逐段 percent-encode（空格用 %20 而非 ``+``，
    兼容性最好）。仅用于一次性下发给绑定用户，绝不写入日志/审计。
    """
    label = f"{quote(str(issuer), safe='')}:{quote(str(account), safe='')}"
    params = "&".join(
        (
            f"secret={quote(str(secret_b32), safe='')}",
            f"issuer={quote(str(issuer), safe='')}",
            "algorithm=SHA1",
            f"digits={digits}",
            f"period={period}",
        )
    )
    return f"otpauth://totp/{label}?{params}"
