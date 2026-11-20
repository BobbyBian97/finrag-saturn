"""轻量全链路追踪：contextvars 传播 + 采样 + 有界内存存储。

约定：只记录结构与耗时，不记录问题/答案正文。关闭时 span 为纯空操作。
"""
from __future__ import annotations

import logging
import random
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from finrag_saturn.observability.metrics import MetricsRegistry
from finrag_saturn.observability.models import (
    SpanRecord,
    TraceRecord,
    clean_attributes,
)

logger = logging.getLogger("finrag.monitor")

_ctx_trace: ContextVar[TraceRecord | None] = ContextVar("finrag_trace", default=None)
_ctx_trace_id: ContextVar[str] = ContextVar("finrag_trace_id", default="")
_ctx_span_id: ContextVar[str] = ContextVar("finrag_span_id", default="")

_TRACE_ID_PATTERN = re.compile(r"[^a-zA-Z0-9_-]")


def _restore(var: ContextVar, token: object, previous: object) -> None:
    """恢复上下文值；跨 yield 的生成器可能在另一线程上下文恢复
    （Starlette ``iterate_in_threadpool`` 每次迭代各自拷贝上下文），
    token 会失效并抛 ``ValueError``，此时退化为 ``set`` 回原值，
    保证 SSE 流式链路正常收尾（不影响其他上下文）。
    """
    try:
        var.reset(token)  # type: ignore[arg-type]
    except ValueError:
        var.set(previous)


def current_trace_id() -> str:
    """当前上下文链路 ID（日志/响应头关联用）；无链路时为空串。"""
    return _ctx_trace_id.get()


def current_span_id() -> str:
    return _ctx_span_id.get()


class SpanHandle:
    """span 句柄：可补充属性/错误标记；未采样或关闭时为空操作。"""

    __slots__ = ("_record",)

    def __init__(self, record: SpanRecord | None) -> None:
        self._record = record

    @property
    def recorded(self) -> bool:
        return self._record is not None

    def set_attribute(self, key: str, value: Any) -> None:
        if self._record is not None:
            self._record.attributes.update(clean_attributes({key: value}))

    def set_attributes(self, attributes: dict[str, Any]) -> None:
        if self._record is not None:
            self._record.attributes.update(clean_attributes(attributes))

    def mark_error(self, error: str = "") -> None:
        if self._record is not None:
            self._record.status = "error"
            if error:
                self._record.error = error[:300]


class TraceHandle:
    """一次链路句柄；即使未采样也携带 trace_id，便于日志与响应头关联。"""

    __slots__ = ("trace_id", "sampled", "_trace", "_root")

    def __init__(self, trace_id: str, trace: TraceRecord | None) -> None:
        self.trace_id = trace_id
        self.sampled = trace is not None
        self._trace = trace
        self._root: SpanHandle | None = None

    def _attach_root(self, span: SpanHandle) -> None:
        self._root = span

    def set_attribute(self, key: str, value: Any) -> None:
        if self._trace is not None:
            self._trace.attributes.update(clean_attributes({key: value}))
        if self._root is not None:
            self._root.set_attribute(key, value)

    def mark_error(self, error: str = "") -> None:
        if self._trace is not None:
            self._trace.status = "error"
        if self._root is not None:
            self._root.mark_error(error)


class TraceStore:
    """最近链路环形缓冲；并发安全。"""

    def __init__(self, max_traces: int = 500) -> None:
        self._lock = threading.Lock()
        self._traces: deque[TraceRecord] = deque(maxlen=max(1, max_traces))

    def configure(self, max_traces: int) -> None:
        with self._lock:
            self._traces = deque(self._traces, maxlen=max(1, max_traces))

    def add(self, trace: TraceRecord) -> None:
        with self._lock:
            self._traces.append(trace)

    def recent(self, limit: int = 50) -> list[TraceRecord]:
        with self._lock:
            items = list(self._traces)[-max(1, limit) :]
        return list(reversed(items))

    def get(self, trace_id: str) -> TraceRecord | None:
        with self._lock:
            for trace in self._traces:
                if trace.trace_id == trace_id:
                    return trace
        return None

    def clear(self) -> None:
        with self._lock:
            self._traces.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._traces)


def _normalize_trace_id(raw: str | None) -> str:
    if raw:
        candidate = _TRACE_ID_PATTERN.sub("", raw.strip())[:64]
        if candidate:
            return candidate
    return uuid.uuid4().hex


class Tracer:
    """追踪器：trace() 开启一条链路，span() 记录链路内阶段。"""

    def __init__(self, metrics: MetricsRegistry) -> None:
        self.metrics = metrics
        self.store = TraceStore()
        self.enabled = False
        self.sample_rate = 0.0
        self.slow_ms = 3000

    def configure(
        self,
        *,
        enabled: bool,
        sample_rate: float,
        slow_ms: int,
        max_traces: int,
    ) -> None:
        self.enabled = enabled
        self.sample_rate = max(0.0, min(1.0, float(sample_rate)))
        self.slow_ms = max(0, int(slow_ms))
        self.store.configure(max_traces)

    def _should_sample(self, force: bool) -> bool:
        if force or self.sample_rate >= 1.0:
            return True
        if self.sample_rate <= 0.0:
            return False
        return random.random() < self.sample_rate

    @contextmanager
    def trace(
        self,
        name: str,
        *,
        trace_id: str | None = None,
        force: bool = False,
        **attributes: Any,
    ) -> Iterator[TraceHandle]:
        """开启一次链路；未采样时仍设置 trace_id 上下文供日志关联。"""
        if not self.enabled:
            yield TraceHandle("", None)
            return

        normalized_id = _normalize_trace_id(trace_id)
        sampled = self._should_sample(force)
        trace = (
            TraceRecord(
                trace_id=normalized_id,
                name=name,
                started_at=time.time(),
                attributes=clean_attributes(attributes),
            )
            if sampled
            else None
        )

        previous_trace_id = _ctx_trace_id.get()
        token_trace_id = _ctx_trace_id.set(normalized_id)
        token_trace = None
        previous_trace = None
        if trace is not None:
            previous_trace = _ctx_trace.get()
            token_trace = _ctx_trace.set(trace)
        token_span = _ctx_span_id.set("")
        handle = TraceHandle(normalized_id, trace)
        started = time.perf_counter()

        try:
            with self.span(name, root=True, **attributes) as root_span:
                handle._attach_root(root_span)
                yield handle
        except BaseException:
            if trace is not None:
                trace.status = "error"
            raise
        finally:
            if trace is not None:
                trace.duration_ms = (time.perf_counter() - started) * 1000
                trace.slow = self.slow_ms > 0 and trace.duration_ms >= self.slow_ms
                self.store.add(trace)
                if trace.slow:
                    logger.warning(
                        "slow_trace %s %.1fms",
                        name,
                        trace.duration_ms,
                        extra={
                            "event": "slow_trace",
                            "trace": name,
                            "duration_ms": round(trace.duration_ms, 1),
                            "status": trace.status,
                        },
                    )
            _restore(_ctx_span_id, token_span, "")
            if token_trace is not None:
                _restore(_ctx_trace, token_trace, previous_trace)
            _restore(_ctx_trace_id, token_trace_id, previous_trace_id)

    @contextmanager
    def span(self, name: str, *, root: bool = False, **attributes: Any) -> Iterator[SpanHandle]:
        """记录一个阶段；自动挂到当前 span 之下并汇总指标。"""
        if not self.enabled:
            yield SpanHandle(None)
            return

        trace = _ctx_trace.get()
        span_id = uuid.uuid4().hex[:16]
        parent_id = None if root else (_ctx_span_id.get() or None)
        started = time.perf_counter()
        record = (
            SpanRecord(
                trace_id=trace.trace_id,
                span_id=span_id,
                parent_id=parent_id,
                name=name,
                start_ms=(time.time() - trace.started_at) * 1000,
                attributes=clean_attributes(attributes),
            )
            if trace is not None
            else None
        )
        handle = SpanHandle(record)
        previous_span_id = _ctx_span_id.get()
        token = _ctx_span_id.set(span_id)
        status = "ok"

        try:
            yield handle
        except BaseException as exc:
            status = "error"
            handle.mark_error(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            duration_ms = (time.perf_counter() - started) * 1000
            if record is not None:
                record.duration_ms = duration_ms
                trace.spans.append(record)
            self.metrics.observe(
                "finrag_span_duration_seconds",
                duration_ms / 1000.0,
                (("span", name),),
            )
            self.metrics.inc_counter(
                "finrag_span_total", 1.0, (("span", name), ("status", status))
            )
            if self.slow_ms > 0 and duration_ms >= self.slow_ms:
                logger.warning(
                    "slow_span %s %.1fms",
                    name,
                    duration_ms,
                    extra={
                        "event": "slow_span",
                        "span": name,
                        "duration_ms": round(duration_ms, 1),
                        "status": status,
                    },
                )
            _restore(_ctx_span_id, token, previous_span_id)
