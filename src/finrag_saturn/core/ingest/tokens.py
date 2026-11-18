"""Token 估算与切片预算（P0-4）。

保守上界：非 ASCII 字符按 1 token/字符；ASCII 字母数字按 3 字符/token；
其余 ASCII（空白/标点）按 2 字符/token。全部用 C 层 translate/encode
实现，避免 10.9MB 文本上的 Python 级逐字符扫描。
"""
from __future__ import annotations

import math
import string

_ASCII_ALNUM = string.ascii_letters + string.digits
_WS = " \t\r\n\v\f"
_DELETE_ALNUM = str.maketrans("", "", _ASCII_ALNUM)
_DELETE_WS = str.maketrans("", "", _WS)

# 上下文前缀的最大预留字符数：100 字前缀（context.PREFIX_MAX_CHARS）
# + "【】\n" 3 个包装字符（context.index_text），保证边界配置不超 token 预算。
PREFIX_RESERVE_CHARS = 103


def estimate_tokens(text: str) -> int:
    """返回文本 token 数的保守上界（默认中文 1 字符≈1 token）。"""
    if not text:
        return 0
    ascii_text = text if text.isascii() else text.encode("ascii", "ignore").decode("ascii")
    ascii_total = len(ascii_text)
    non_ascii = len(text) - ascii_total
    ascii_alnum = ascii_total - len(ascii_text.translate(_DELETE_ALNUM))
    ascii_ws = ascii_total - len(ascii_text.translate(_DELETE_WS))
    ascii_other = max(0, ascii_total - ascii_alnum - ascii_ws)
    return non_ascii + math.ceil(ascii_alnum / 3) + math.ceil(ascii_other / 2)


def effective_chars(
    max_tokens: int,
    *,
    chars_per_token: float = 1.0,
    safety: float = 0.85,
    reserve_prefix_chars: int = 0,
    floor: int = 64,
) -> int:
    """把 token 预算折算为字符预算；有前缀预留时 floor 归零（P1-1/N4）。"""
    budget = int(max_tokens * chars_per_token * safety)
    if reserve_prefix_chars:
        floor = 0
        budget = min(
            budget, int(max_tokens * chars_per_token) - reserve_prefix_chars
        )
    return max(floor, budget)
