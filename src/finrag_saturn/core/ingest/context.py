"""确定性上下文前缀（P0-2/P0-5）：纯函数、不入库、运行期开关。

前缀只依赖 ``chunk.anchor``，不含时间/随机量；embedding、BM25 与提示词
共用同一函数。``prefix_enabled=False`` 时必须无条件退回原文，即使旧
chunk 的 anchor 已记录 ``context_version=1``。
"""
from __future__ import annotations

import re

from finrag_saturn.types import Chunk

PREFIX_MAX_CHARS = 100
_SECTION_MAX_CHARS = 40
_TITLE_MAX_CHARS = 40
_CLAUSE_MAX_CHARS = 20
_TABLE_DESC_MAX_CHARS = 60
_BRACKET_NO_RE = re.compile(r"\[(\d+)\]")
_UNIT_LABEL_RE = re.compile(r"^(?:金额单位|金額單位|单位|單位)\s*[:：]?\s*")
# 前缀来自第三方文档锚点（标题/章节/条款/表头），与正文同样不得携带可
# 闭合资料区的定界符或伪造来源标记（提示词注入面）。
_MATERIAL_TAG_RE = re.compile(r"<<<\s*资料\s*(开始|结束)\s*>>>")
_ANGLE_RUN_RE = re.compile(r"<{3,}|>{3,}")
_SOURCE_TAG_RE = re.compile(r"【\s*来源([^】\n]*)】")
_LOOSE_SOURCE_RE = re.compile(r"【\s*来源")
_INVISIBLE_RE = re.compile("[​-‏‪-‮⁠-⁤﻿]")


def _sanitize(text: str) -> str:
    """中和来源文本中的引用编号、定界符与伪造来源标记（P2-11 / 注入面）。"""
    text = _INVISIBLE_RE.sub("", text)
    text = _MATERIAL_TAG_RE.sub(r"［资料\1］", text)
    text = _ANGLE_RUN_RE.sub(
        lambda m: ("＜" if m.group().startswith("<") else "＞") * len(m.group()),
        text,
    )
    text = _SOURCE_TAG_RE.sub(r"［来源\1］", text)
    text = _LOOSE_SOURCE_RE.sub("［来源", text)
    return _BRACKET_NO_RE.sub(r"（\1）", text)


def _cap(text: str, limit: int) -> str:
    text = _sanitize(str(text))
    return text[:limit]


def _section_text(anchor: dict) -> str:
    raw = anchor.get("section_path") or []
    if not isinstance(raw, (list, tuple)):
        return ""
    path = [_sanitize(str(item)) for item in raw if item]
    while path and len(" › ".join(path)) > _SECTION_MAX_CHARS:
        path = path[:-1]  # 从最深一层开始丢弃
    return " › ".join(path)[:_SECTION_MAX_CHARS]


def _unit_view(value: str) -> str:
    """单位行原样入库；前缀只取值部分，避免“单位:单位：人民币元”重复。"""
    text = _sanitize(str(value)).strip().strip("（）()").strip()
    return _UNIT_LABEL_RE.sub("", text).strip()


def _row_range(anchor: dict) -> tuple[int, int] | None:
    """只展示合法的 1-based 数据行区间；0/0 等旧 anchor 视为无数据行。"""
    try:
        start = int(anchor.get("row_start"))
        end = int(anchor.get("row_end"))
    except (TypeError, ValueError):
        return None
    if start < 1 or end < start:
        return None
    return start, end


def _table_desc(anchor: dict) -> str:
    parts: list[str] = []
    header = anchor.get("table_header")
    if header:
        value = _sanitize(str(header))
        if len(value) > 40:
            value = _safe_cut(value, 40) + "…"
        parts.append(f"表头:{value}")
    unit = anchor.get("table_unit")
    if unit:
        value = _unit_view(str(unit))
        if len(value) > 20:
            value = _safe_cut(value, 20) + "…"
        if value:
            parts.append(f"单位:{value}")
    rows = _row_range(anchor)
    if rows is not None:
        parts.append(f"行 {rows[0]}-{rows[1]}")
    desc = "｜".join(parts)
    if len(desc) > _TABLE_DESC_MAX_CHARS:
        # 先丢单位，再截表头，最后保留行区间。
        parts = [p for p in parts if not p.startswith("单位:")]
        desc = "｜".join(parts)
        if len(desc) > _TABLE_DESC_MAX_CHARS:
            head = parts[0] if parts else ""
            rest = [p for p in parts[1:]]
            available = _TABLE_DESC_MAX_CHARS - len("｜".join(rest))
            if available > 4:
                head = _safe_cut(head, max(1, available - 1)) + "…"
            desc = "｜".join([head, *rest]) if head else "｜".join(rest)
    # 截断点不得落在数字串中间（行号/金额），回退到数字串起点。
    return _safe_cut(desc, _TABLE_DESC_MAX_CHARS)


def _safe_cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = limit
    # 切点落在数字串中间时回退到数字串起点。
    while 0 < cut < len(text) and text[cut - 1].isdigit() and text[cut].isdigit():
        cut -= 1
    return text[:cut] if cut > 0 else text[:limit]


def prefix_for(chunk: Chunk, *, prefix_enabled: bool = True) -> str:
    """返回不含外侧【】的前缀文本；无前缀时返回空串。"""
    if not prefix_enabled:
        return ""
    anchor = chunk.anchor or {}
    try:
        strategy_version = int(anchor.get("strategy_version") or 1)
    except (TypeError, ValueError):
        strategy_version = 1
    if strategy_version < 2 or anchor.get("context_version") != 1:
        return ""

    title = _cap(anchor.get("title") or "", _TITLE_MAX_CHARS)
    section = _section_text(anchor)
    parts = [value for value in (title, section) if value]

    if anchor.get("block_kind") == "table" or chunk.is_table:
        desc = _table_desc(anchor)
        if desc:
            parts.append(desc)
    else:
        clause = _cap(anchor.get("clause") or "", _CLAUSE_MAX_CHARS)
        if clause:
            parts.append(clause)

    text = "｜".join(parts)
    if len(text) > PREFIX_MAX_CHARS:
        # 依次丢弃最深 section、截断 clause/title，最后硬截断。
        if section:
            while parts and len("｜".join(parts)) > PREFIX_MAX_CHARS:
                parts.pop(1)
                break
            text = "｜".join(parts)
        if len(text) > PREFIX_MAX_CHARS and len(parts) > 1:
            parts[-1] = parts[-1][:8]
            text = "｜".join(parts)
        if len(text) > PREFIX_MAX_CHARS and parts:
            parts[0] = parts[0][:20]
            text = "｜".join(parts)
        text = _safe_cut(text, PREFIX_MAX_CHARS)
    return text


def index_text(chunk: Chunk, *, prefix_enabled: bool = True) -> str:
    """embedding/BM25 共用索引文本：有前缀时 ``【前缀】\\n正文``。"""
    prefix = prefix_for(chunk, prefix_enabled=prefix_enabled)
    return f"【{prefix}】\n{chunk.text}" if prefix else chunk.text


def prompt_suffix(chunk: Chunk, *, prefix_enabled: bool = True) -> str:
    """提示词来源行；无前缀时为空串，原文仍紧贴 ``[n] ``。"""
    prefix = prefix_for(chunk, prefix_enabled=prefix_enabled)
    return f"\n【来源】{prefix}" if prefix else ""
