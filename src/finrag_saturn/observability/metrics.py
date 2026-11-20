"""进程内指标聚合：counter/gauge/histogram + Prometheus 文本渲染。

零第三方依赖；线程安全；样本数有界（生产可用，避免内存膨胀）。
"""
from __future__ import annotations

import math
import threading
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
    120.0,
)

LabelItems = Iterable[tuple[str, str]]
_MetricKey = tuple[str, tuple[tuple[str, str], ...]]

# 指标族语义（Prometheus 文本格式的 # HELP；未知指标只渲染 # TYPE）。
# 单行纯 ASCII：exposition format 不允许 HELP 内换行。
_HELP: dict[str, str] = {
    "finrag_http_requests_total": "HTTP requests processed, by route and status code.",
    "finrag_http_errors_total": "HTTP requests that ended in an unhandled exception.",
    "finrag_http_request_duration_seconds": "HTTP request latency in seconds.",
    "finrag_inflight_requests": "Requests currently being processed.",
    "finrag_qa_outcomes_total": "QA answers by outcome (answered/refused/no_answer).",
    "finrag_qa_citations": "Number of citations attached to each QA answer.",
    "finrag_ingest_total": "Document ingest jobs by format and status.",
    "finrag_span_duration_seconds": "Pipeline span latency in seconds.",
    "finrag_span_total": "Pipeline spans by name and status.",
    "finrag_retrieval_routes_total": "Retrieval routing decisions by route.",
}


def _key(name: str, labels: LabelItems = ()) -> _MetricKey:
    return name, tuple(sorted((str(k), str(v)) for k, v in labels))


def _render_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""

    def escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')

    body = ",".join(f'{key}="{escape(value)}"' for key, value in labels)
    return "{" + body + "}"


class _Histogram:
    __slots__ = ("count", "total", "bucket_counts", "samples", "cursor", "_max_samples")

    def __init__(self, max_samples: int) -> None:
        self.count = 0
        self.total = 0.0
        self.bucket_counts = [0] * len(_BUCKETS)
        self.samples: list[float] = []
        self.cursor = 0
        self._max_samples = max(0, max_samples)

    def observe(self, value: float) -> None:
        self.count += 1
        self.total += value
        for idx, bound in enumerate(_BUCKETS):
            if value <= bound:
                self.bucket_counts[idx] += 1
        if self._max_samples <= 0:
            return
        if len(self.samples) < self._max_samples:
            self.samples.append(value)
        else:
            # 环形覆盖：样本有界，分位数近似
            self.samples[self.cursor % self._max_samples] = value
            self.cursor += 1

    def quantile(self, q: float) -> float:
        if not self.samples:
            return 0.0
        ordered = sorted(self.samples)
        index = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
        return ordered[index]


class MetricsRegistry:
    """线程安全聚合器；snapshot 供 JSON 端点，render_prometheus 供采集。"""

    def __init__(self, *, max_samples: int = 2000) -> None:
        self._lock = threading.Lock()
        self._max_samples = max(1, max_samples)
        self._counters: dict[_MetricKey, float] = defaultdict(float)
        self._histograms: dict[_MetricKey, _Histogram] = {}
        self._gauges: dict[_MetricKey, float] = defaultdict(float)

    def configure(self, *, max_samples: int) -> None:
        with self._lock:
            self._max_samples = max(1, max_samples)

    # --- 写入 ---

    def inc_counter(
        self, name: str, value: float = 1.0, labels: LabelItems = ()
    ) -> None:
        with self._lock:
            self._counters[_key(name, labels)] += value

    def inc_gauge(self, name: str, value: float = 1.0, labels: LabelItems = ()) -> None:
        with self._lock:
            self._gauges[_key(name, labels)] += value

    def dec_gauge(self, name: str, value: float = 1.0, labels: LabelItems = ()) -> None:
        with self._lock:
            self._gauges[_key(name, labels)] -= value

    def set_gauge(self, name: str, value: float, labels: LabelItems = ()) -> None:
        with self._lock:
            self._gauges[_key(name, labels)] = value

    def observe(self, name: str, value: float, labels: LabelItems = ()) -> None:
        key = _key(name, labels)
        with self._lock:
            histogram = self._histograms.get(key)
            if histogram is None:
                histogram = _Histogram(self._max_samples)
                self._histograms[key] = histogram
            histogram.observe(max(0.0, float(value)))

    # --- 读取 ---

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            counters = [
                {"name": key[0], "labels": dict(key[1]), "value": round(value, 6)}
                for key, value in sorted(self._counters.items())
            ]
            gauges = [
                {"name": key[0], "labels": dict(key[1]), "value": round(value, 6)}
                for key, value in sorted(self._gauges.items())
            ]
            histograms = [
                {
                    "name": key[0],
                    "labels": dict(key[1]),
                    "count": histogram.count,
                    "sum": round(histogram.total, 6),
                    "p50_ms": round(histogram.quantile(0.50) * 1000, 3),
                    "p95_ms": round(histogram.quantile(0.95) * 1000, 3),
                    "p99_ms": round(histogram.quantile(0.99) * 1000, 3),
                }
                for key, histogram in sorted(self._histograms.items())
            ]
        return {"counters": counters, "gauges": gauges, "histograms": histograms}

    def render_prometheus(self) -> str:
        with self._lock:
            counters = {
                key: value for key, value in sorted(self._counters.items())
            }
            gauges = {key: value for key, value in sorted(self._gauges.items())}
            histograms = {
                key: (
                    histogram.count,
                    histogram.total,
                    list(histogram.bucket_counts),
                )
                for key, histogram in sorted(self._histograms.items())
            }

        lines: list[str] = []

        def _metadata(name: str, type_name: str) -> None:
            help_text = _HELP.get(name)
            if help_text is not None:
                lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} {type_name}")

        counter_names = sorted({key[0] for key in counters})
        for name in counter_names:
            _metadata(name, "counter")
            for key, value in counters.items():
                if key[0] == name:
                    lines.append(f"{name}{_render_labels(key[1])} {value:g}")

        gauge_names = sorted({key[0] for key in gauges})
        for name in gauge_names:
            _metadata(name, "gauge")
            for key, value in gauges.items():
                if key[0] == name:
                    lines.append(f"{name}{_render_labels(key[1])} {value:g}")

        histogram_names = sorted({key[0] for key in histograms})
        for name in histogram_names:
            _metadata(name, "histogram")
            for key, (count, total, bucket_counts) in histograms.items():
                if key[0] != name:
                    continue
                base_labels = key[1]
                for bound, bucket_count in zip(_BUCKETS, bucket_counts):
                    labels = base_labels + (("le", f"{bound:g}"),)
                    lines.append(
                        f"{name}_bucket{_render_labels(labels)} {bucket_count}"
                    )
                inf_labels = base_labels + (("le", "+Inf"),)
                lines.append(f"{name}_bucket{_render_labels(inf_labels)} {count}")
                lines.append(f"{name}_sum{_render_labels(base_labels)} {total:g}")
                lines.append(f"{name}_count{_render_labels(base_labels)} {count}")
        return "\n".join(lines) + "\n"

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._gauges.clear()
            self._histograms.clear()
