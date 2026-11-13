"""监控数据模型：Trace/Span 记录与安全序列化。

只保存结构与耗时；调用方不得写入问题/答案正文（NF-05/NF-06）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

_MAX_ATTR_CHARS = 200


def clean_attributes(attributes: dict[str, Any]) -> dict[str, Any]:
    """只保留可安全输出的短标量，避免正文或大对象进入监控缓冲区。"""
    cleaned: dict[str, Any] = {}
    for key, value in attributes.items():
        if value is None:
            continue
        if isinstance(value, (bool, int, float)):
            cleaned[str(key)] = value
        elif isinstance(value, str):
            cleaned[str(key)] = (
                value if len(value) <= _MAX_ATTR_CHARS else value[:_MAX_ATTR_CHARS] + "…"
            )
        else:
            cleaned[str(key)] = str(value)[:_MAX_ATTR_CHARS]
    return cleaned


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class SpanRecord:
    trace_id: str
    span_id: str
    name: str
    start_ms: float
    duration_ms: float = 0.0
    parent_id: str | None = None
    status: str = "ok"
    attributes: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_id": self.parent_id,
            "name": self.name,
            "start_ms": round(self.start_ms, 3),
            "duration_ms": round(self.duration_ms, 3),
            "status": self.status,
            "attributes": dict(self.attributes),
            "error": self.error,
        }


@dataclass
class TraceRecord:
    trace_id: str
    name: str
    started_at: float
    duration_ms: float = 0.0
    status: str = "ok"
    attributes: dict[str, Any] = field(default_factory=dict)
    spans: list[SpanRecord] = field(default_factory=list)
    slow: bool = False

    def to_dict(self, *, include_spans: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "trace_id": self.trace_id,
            "name": self.name,
            "started_at": _iso(self.started_at),
            "duration_ms": round(self.duration_ms, 3),
            "status": self.status,
            "slow": self.slow,
            "attributes": dict(self.attributes),
            "span_count": len(self.spans),
        }
        if include_spans:
            payload["spans"] = [
                span.to_dict() for span in sorted(self.spans, key=lambda item: item.start_ms)
            ]
        return payload
