"""全链路可观测性：追踪（trace/span）、指标（JSON/Prometheus）、结构化日志。

零第三方依赖；由组合根 ``bootstrap`` 按 Settings 配置总开关。
"""
from finrag_saturn.observability.hub import (
    MonitoringHub,
    current_span_id,
    current_trace_id,
    monitor,
)

__all__ = [
    "MonitoringHub",
    "current_span_id",
    "current_trace_id",
    "monitor",
]
