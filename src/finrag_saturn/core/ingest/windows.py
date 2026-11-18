"""固定窗口切分与数字边界守卫（P0-1）。

性能约束：禁止生成全量保护区间列表，也禁止每个窗口遍历全部区间。
数字守卫只在两个切点（窗口末尾、下一窗口起点）做 ±64 字符邻域检测；
邻域候选触及边界时按 cap 有限扩展，精确正则只作用于候选子串。因此
总复杂度为 O(n)（证明见 split_windows 注释）。

受保护 token 同时覆盖 ASCII 与全角写法（PDF/Word 转换文本常见
``２０２４年１２月３１日``、``１２．５亿元``、``２０２４．１２．３１``）；
直接扩展字符类而非 NFKC 归一化，以保证源偏移不变。
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass

_BOUNDARY_RE = re.compile(r"[。！？；\n.!?;]")
_DIGIT_CHARS = frozenset("0123456789０１２３４５６７８９")
_PROTECTED_RE = re.compile(
    r"(?:"
    # 日期：2024-12-31 / ２０２４年１２月３１日 / ２０２４．１２．３１
    r"\d{4}\s*[-/年.．／－]\s*\d{1,2}"
    r"(?:\s*[-/月.．／－]\s*\d{1,2}\s*日?)?"
    # 货币金额：¥100 / ＄１，２３４．５６
    r"|[¥￥$＄]\s?[-+−–－]?\d[\d,，]*(?:[.．]\d+)?"
    # 千分位：1,234.56 / １，２３４．５６
    r"|[-+−–－]?\d{1,3}(?:[,，]\d{3})+(?:[.．]\d+)?"
    # 数字 + 单位：12.5亿元 / １２．５％
    r"|[-+−–－]?\d+(?:[.．]\d+)?\s*"
    r"(?:%|％|个百分点|亿元|万元|千元|百万元|元|美元|港元|股|人|家|项)"
    # 小数：12.5 / １２．５
    r"|[-+−–－]?\d+[.．]\d+"
    # 裸年份（含全角）：2024 / ２０２４
    r"|(?:19|20|１９|２０)\d{2}"
    r")"
)
# 连续数值核心（不含单位/年份约束）：仅用于扩张耗尽后的超长 token 兜底判定。
_CORE_NUM_RE = re.compile(r"[-+−–－]?\d[\d,，]*(?:[.．]\d+)?")
# 宽泛预过滤字符类：_PROTECTED_RE 所有 token 字符的超集（ASCII + 全角）。
_TOKEN_CHARS = frozenset(
    "0123456789０１２３４５６７８９¥￥$＄+-−–,，.．/／\t\r\n %％－年月日"
    "股人家项元美港百千万亿个分点"
)
_BROAD_RE = re.compile(
    r"[0-9０-９¥￥$＄+\-\u2212\u2013\u2014－]"
    r"[0-9０-９¥￥$＄+\-\u2212\u2013\u2014－,，.．/／\s%％年月日"
    r"股人家项元美港百千万亿个分点]*"
)
_HARD_CUT_WARNING = "protected_token_hard_cut"


@dataclass(frozen=True)
class Piece:
    text: str
    char_start: int
    char_end: int
    warning: tuple[str, ...] = ()


def _is_decimal_dot(text: str, index: int) -> bool:
    """index 处的 ASCII 句点是否为数值内部小数点（两侧均为数字）。"""
    return (
        text[index] == "."
        and index > 0
        and index + 1 < len(text)
        and text[index - 1] in _DIGIT_CHARS
        and text[index + 1] in _DIGIT_CHARS
    )


def _token_span_containing(
    text: str, pos: int, *, cap: int
) -> tuple[tuple[int, int] | None, bool]:
    """返回 (包含 pos 的保护区间或 None, 是否 token 超长无法容纳)。

    只在 pos±64 邻域运行宽泛预过滤；候选触及邻域边界时按 cap 向外扩展，
    最多 10 次。精确正则只对候选子串执行，避免全量扫描。扩张耗尽时先在
    候选区间验证是否确有包含 pos 的受保护 token：空格分隔的长数字串等
    良性序列不得误报 protected_token_hard_cut。
    """
    n = len(text)
    if pos <= 0 or pos >= n:
        return None, False
    if text[pos - 1] not in _TOKEN_CHARS and text[pos] not in _TOKEN_CHARS:
        return None, False
    lo, hi = max(0, pos - 64), min(n, pos + 64)
    for _ in range(10):
        expanded = False
        for m in _BROAD_RE.finditer(text, lo, hi):
            s, e = m.span()
            if s < pos < e:
                if s == lo and lo > 0 and text[lo - 1] in _TOKEN_CHARS:
                    lo = max(0, lo - cap)
                    expanded = True
                    break
                if e == hi and hi < n and text[hi] in _TOKEN_CHARS:
                    hi = min(n, hi + cap)
                    expanded = True
                    break
                for pm in _PROTECTED_RE.finditer(text, s, e):
                    ps, pe = pm.span()
                    if ps < pos < pe:
                        return (ps, pe), False
                return None, False
            if s >= pos:
                return None, False
        if not expanded:
            return None, False
    # 扩张耗尽：候选区间内确有包含 pos 的受保护 token 才算硬切；仅当 token
    # 长于 cap（窗口）时标记无法容纳，否则交给调用方按普通守卫回退切点。
    for pm in _PROTECTED_RE.finditer(text, lo, hi):
        ps, pe = pm.span()
        if ps < pos < pe:
            return (ps, pe), pe - ps > cap
    # 完整 token 未能在扩张范围内闭合（超长数值）：退而检查包含 pos 的连续
    # 数值核心，仅当核心本身长于窗口（必然被硬切）才告警。空格分隔的短数字
    # 串核心长度 ≤ cap，不会误报。
    for cm in _CORE_NUM_RE.finditer(text, lo, hi):
        cs, ce = cm.span()
        if cs < pos < ce and ce - cs > cap:
            return (cs, ce), True
    return None, False


def split_windows(
    text: str, *, size: int, overlap: int, base_offset: int = 0
) -> list[Piece]:
    """固定窗口 + 句读回退 + 数字守卫。

    复杂度：overlap ≤ size/2 时每次前进 ≥ size/2，窗口数 W ≤ 2n/size+1；
    每窗口句读扫描 ≤ size，数字守卫单次 O(128+10·size)，总 O(n)。
    """
    size = max(size, 1)
    overlap = max(0, min(overlap, size // 2))
    n = len(text)
    if n <= size:
        lead = len(text) - len(text.lstrip())
        trail = len(text) - len(text.rstrip())
        stripped = text.strip()
        if not stripped:
            return []
        return [
            Piece(
                stripped,
                base_offset + lead,
                base_offset + n - trail,
            )
        ]

    pieces: list[Piece] = []
    start = 0
    while start < n:
        end = min(start + size, n)
        warnings: list[str] = []
        if end < n:
            # 句读回退：只扫描当前窗口尾部 40%，保留最后一个合法句界。
            # 数值内部的 ASCII 句点（长小数 / 点分日期）不得作为句界。
            tail_start = start + int(size * 0.6)
            last = deque(
                _BOUNDARY_RE.finditer(text, tail_start, end), maxlen=1
            )
            if last and _is_decimal_dot(text, last[0].start()):
                # 常见文本不会命中；仅数值句点落尾时重扫尾部找前一句界。
                previous = None
                for match in _BOUNDARY_RE.finditer(text, tail_start, end):
                    if not _is_decimal_dot(text, match.start()):
                        previous = match
                last = [previous] if previous is not None else []
            if last:
                end = last[0].end()
            span, exhausted = _token_span_containing(text, end, cap=size)
            if exhausted:
                warnings.append(_HARD_CUT_WARNING)
            elif span is not None and span[0] < end:
                if span[0] > start:
                    end = span[0]
                else:
                    # 病态超长 token：硬切但必须带 warning。
                    warnings.append(_HARD_CUT_WARNING)
            if end <= start:
                end = min(start + size, n)
        piece = text[start:end]
        lead = len(piece) - len(piece.lstrip())
        trail = len(piece) - len(piece.rstrip())
        if piece.strip():
            pieces.append(
                Piece(
                    piece.strip(),
                    base_offset + start + lead,
                    base_offset + end - trail,
                    tuple(warnings),
                )
            )
        if end >= n:
            break
        nxt = max(end - overlap, start + 1)
        span, exhausted = _token_span_containing(text, nxt, cap=size)
        if exhausted:
            # 无法容纳的受保护 token：取消本块 overlap，切点仍是 end。
            nxt = end
        elif span is not None:
            nxt = span[1] if span[1] < end else end
        if nxt <= start:
            nxt = end
        start = nxt
    return pieces
