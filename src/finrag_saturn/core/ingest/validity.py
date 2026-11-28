"""R-06 法规时效：文档 effective/expiry 日期判定（纯函数）。"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any


def parse_iso_date(value: Any) -> date | None:
    """解析 ``YYYY-MM-DD`` 或 ISO datetime；空/非法返回 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        if "T" in text or " " in text:
            normalized = text.replace("Z", "+00:00")
            return datetime.fromisoformat(normalized).date()
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def document_is_current(doc: Any, *, today: date | None = None) -> bool:
    """文档是否处于有效期：effective <= today <= expiry（边界含当天）。

    日期缺失表示不限制；非法日期按「不限制」处理（不因脏数据隐藏文档）。
    """
    current = today or datetime.now(timezone.utc).date()
    start = parse_iso_date(getattr(doc, "effective_date", None))
    end = parse_iso_date(getattr(doc, "expiry_date", None))
    if start is not None and current < start:
        return False
    if end is not None and current > end:
        return False
    return True
