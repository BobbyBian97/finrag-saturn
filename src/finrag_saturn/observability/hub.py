"""监控门面：统一配置入口 + trace/metric 访问点。

bootstrap 在组合根调用 ``monitor.configure(settings)``；业务代码只依赖
``monitor.span()``/``monitor.trace()``，关闭时为零开销空操作。
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from finrag_saturn.config import Settings
from finrag_saturn.observability.logging_setup import configure_logging, resolve_format
from finrag_saturn.observability.metrics import MetricsRegistry
from finrag_saturn.observability.tracing import (
    SpanHandle,
    TraceHandle,
    Tracer,
    current_span_id,
    current_trace_id,
)


class MonitoringHub:
    """全链路监控配置与访问门面（进程内单例）。"""

    def __init__(self) -> None:
        self.metrics = MetricsRegistry()
        self.tracer = Tracer(self.metrics)
        self._enabled = False
        self._env = "dev"
        self._sample_rate = 0.0
        self._slow_ms = 0
        self._log_level = "INFO"
        self._log_format = "text"
        self._log_file = ""

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def env(self) -> str:
        return self._env

    @property
    def sample_rate(self) -> float:
        return self._sample_rate

    @property
    def slow_ms(self) -> int:
        return self._slow_ms

    @property
    def log_format(self) -> str:
        return self._log_format

    @property
    def traces(self):
        return self.tracer.store

    def configure(self, settings: Settings) -> None:
        """按 Settings 更新监控行为；日志配置幂等，不清空已采集数据。"""
        env = (settings.env or "dev").strip().lower()
        enabled = bool(settings.monitoring_enable)
        sample_rate = float(settings.monitoring_sample_rate)
        if sample_rate < 0:
            sample_rate = 1.0 if env == "dev" else 0.2
        sample_rate = max(0.0, min(1.0, sample_rate))

        self._enabled = enabled
        self._env = env
        self._sample_rate = sample_rate
        self._slow_ms = max(0, int(settings.monitoring_slow_ms))
        self._log_level = settings.monitoring_log_level or "INFO"
        self._log_format = resolve_format(settings.monitoring_log_format, env)
        self._log_file = settings.monitoring_log_file

        self.metrics.configure(max_samples=settings.monitoring_max_samples)
        self.tracer.configure(
            enabled=enabled,
            sample_rate=sample_rate,
            slow_ms=self._slow_ms,
            max_traces=settings.monitoring_max_traces,
        )
        # 即使监控关闭也保持统一日志级别/格式，避免环境间日志行为漂移
        configure_logging(
            level=self._log_level,
            env=env,
            log_format=self._log_format,
            log_file=self._log_file,
        )

    @contextmanager
    def trace(self, name: str, **kwargs: Any) -> Iterator[TraceHandle]:
        with self.tracer.trace(name, **kwargs) as handle:
            yield handle

    @contextmanager
    def span(self, name: str, **attributes: Any) -> Iterator[SpanHandle]:
        with self.tracer.span(name, **attributes) as handle:
            yield handle

    def recent_traces(self, limit: int = 50) -> list[dict[str, Any]]:
        return [
            trace.to_dict(include_spans=False)
            for trace in self.tracer.store.recent(limit=limit)
        ]

    def get_trace(self, trace_id: str) -> dict[str, Any] | None:
        trace = self.tracer.store.get(trace_id)
        return trace.to_dict(include_spans=True) if trace is not None else None

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "env": self._env,
            "sample_rate": self._sample_rate,
            "slow_ms": self._slow_ms,
            "log_format": self._log_format,
            "trace_count": len(self.tracer.store),
            "prometheus_path": "/metrics",
        }

    def snapshot(self) -> dict[str, Any]:
        return {**self.status(), "metrics": self.metrics.snapshot()}

    def render_prometheus(self) -> str:
        return self.metrics.render_prometheus()

    def reset(self) -> None:
        """测试用：关闭监控并清空数据。"""
        self._enabled = False
        self._env = "dev"
        self._sample_rate = 0.0
        self._slow_ms = 0
        self.tracer.configure(enabled=False, sample_rate=0.0, slow_ms=0, max_traces=100)
        self.tracer.store.clear()
        self.metrics.reset()


monitor = MonitoringHub()

__all__ = [
    "MonitoringHub",
    "current_span_id",
    "current_trace_id",
    "monitor",
]
