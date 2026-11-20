"""链路监控路由（NF-07 / T3）：链路查询 / 指标快照 / Prometheus 采集。

权限（T2 之后的口径）：
- ``/api/v1/monitor/*`` JSON 端点走 ``get_current_user``：dev 沿用
  X-FinRAG-User 回退；prod fail-closed（匿名/身份头一律拒绝或落入匿名，
  由 ``_require_viewer`` 拒绝非 admin/auditor）。
- ``/metrics`` **无鉴权**：Prometheus 从 WSL 容器回环采集，不携带会话。
  只输出计数/耗时分位/状态码等聚合值，绝不包含问题/答案正文、用户标识
  或密钥（NF-05/NF-06）；app.py 已将其列入限流豁免路径。
- 监控关闭（FINRAG_MONITORING_ENABLE=false）时数据端点一律 404，
  ``/metrics`` 目标在 Prometheus 侧显示为 down，作为显式信号。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse

from finrag_saturn.api.deps import get_container, get_current_user
from finrag_saturn.bootstrap import Container
from finrag_saturn.core.exceptions import NotFoundError, PermissionDeniedError
from finrag_saturn.observability import monitor
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1/monitor", tags=["monitor"])
metrics_router = APIRouter(tags=["monitor"])

# 与管理端「审计检索」同口径：sysadmin 亦可回看链路（生产角色矩阵）。
_VIEWER_ROLES = frozenset({"admin", "auditor", "sysadmin"})


def _require_viewer(user: User, container: Container) -> None:
    if not monitor.enabled:
        raise NotFoundError("链路监控未启用")
    if container.settings.env == "dev":
        return
    if user.role not in _VIEWER_ROLES:
        raise PermissionDeniedError("仅管理员/审计员可查看链路监控")


@router.get("/status")
def status() -> dict[str, Any]:
    """开关与采样状态；不受查看权限限制（便于探活/排障）。"""
    return monitor.status()


@router.get("/traces")
def list_traces(
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """最近链路列表（按开始时间倒序）。"""
    _require_viewer(user, container)
    return {"enabled": True, "traces": monitor.recent_traces(limit=limit)}


@router.get("/traces/{trace_id}")
def get_trace(
    trace_id: str,
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """链路详情：按开始偏移排序的阶段瀑布。"""
    _require_viewer(user, container)
    trace = monitor.get_trace(trace_id)
    if trace is None:
        raise NotFoundError(f"链路不存在或已过期：{trace_id}")
    return trace


@router.get("/metrics")
def metrics_snapshot(
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """指标 JSON 快照（QPS/耗时分位/错误计数/在途请求）。"""
    _require_viewer(user, container)
    return monitor.snapshot()


@metrics_router.get("/metrics", response_class=PlainTextResponse)
def prometheus_metrics() -> PlainTextResponse:
    """Prometheus 文本格式（生产采集入口；无鉴权，只读聚合值）。"""
    if not monitor.enabled:
        raise NotFoundError("链路监控未启用")
    return PlainTextResponse(
        monitor.render_prometheus(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
