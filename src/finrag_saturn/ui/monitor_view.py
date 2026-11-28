"""链路监控可视化：纯标准库数据整形 + HTML 字符串构建（不依赖 UI 框架）。

输入均为监控 API 返回的 dict/list，输出 dataclass 或可直接嵌入页面的字符串；
页面只负责取数与渲染，便于独立单测。
"""
from __future__ import annotations

import html
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StageMeta:
    """链路点位元数据；expected_parents=() 表示链路根。"""

    name: str
    label: str
    layer: str
    purpose: str
    expected_parents: tuple[str, ...] = ()
    optional: bool = False


@dataclass(frozen=True)
class FlowStep:
    """流程图中的一行：branches 的每个元组是一条顺序分支。

    单分支即普通步骤；多分支会渲染为带分支连线的并行路径。
    """

    label: str
    branches: tuple[tuple[str, ...], ...]
    note: str = ""


@dataclass(frozen=True)
class TraceRow:
    trace_id: str
    name: str
    kind: str
    title: str
    route: str
    method: str
    started_at: str
    started_local: str
    status: str
    status_label: str
    duration_ms: float
    slow: bool
    span_count: int
    attributes: dict[str, Any]


@dataclass(frozen=True)
class SpanRow:
    span_id: str
    parent_id: str
    name: str
    status: str
    error: str
    depth: int
    start_ms: float
    duration_ms: float
    attributes: dict[str, Any]


@dataclass(frozen=True)
class WaterfallBar:
    span: SpanRow
    offset_pct: float
    width_pct: float
    is_slow: bool
    is_error: bool
    is_slowest: bool


@dataclass(frozen=True)
class Waterfall:
    kind: str
    total_ms: float
    bars: tuple[WaterfallBar, ...]
    slowest_span: SpanRow | None
    error_count: int
    slow_count: int
    required_missing: tuple[str, ...]
    optional_missing: tuple[str, ...]


@dataclass(frozen=True)
class StageMetric:
    span: str
    label: str
    layer: str
    chain_index: int
    count: int
    error_count: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    optional: bool


# ---------------------------------------------------------------------------
# 链路定义
# ---------------------------------------------------------------------------

_HTTP_REQUEST = StageMeta(
    name="http.request",
    label="HTTP 请求",
    layer="入口层",
    purpose="接收请求并记录路由、状态码与总耗时，是整条链路的根。",
)

_AUDIT_RECORD = StageMeta(
    name="audit.record",
    label="审计记录",
    layer="审计层",
    purpose="写入查询/接入等审计事件，一次请求可出现多次。",
    expected_parents=("http.request", "qa.ask"),
    optional=True,
)

QA_CHAIN: tuple[StageMeta, ...] = (
    _HTTP_REQUEST,
    StageMeta(
        name="qa.ask",
        label="问答编排",
        layer="编排层",
        purpose="串起鉴权、检索、重排、生成与会话落库。",
        expected_parents=("http.request",),
    ),
    StageMeta(
        name="qa.history",
        label="会话历史",
        layer="会话层",
        purpose="读取会话历史消息，供多轮追问使用。",
        expected_parents=("qa.ask",),
        optional=True,
    ),
    StageMeta(
        name="qa.authorize",
        label="权限校验",
        layer="安全治理层",
        purpose="计算用户可见语料与密级范围，过滤越权内容。",
        expected_parents=("qa.ask",),
    ),
    StageMeta(
        name="qa.retrieve",
        label="混合检索",
        layer="检索层",
        purpose="并行执行关键词与向量检索，产出候选证据。",
        expected_parents=("qa.ask",),
    ),
    StageMeta(
        name="retrieval.bm25",
        label="关键词检索",
        layer="检索层",
        purpose="基于 BM25 的关键词召回。",
        expected_parents=("qa.retrieve",),
    ),
    StageMeta(
        name="retrieval.vector",
        label="向量检索",
        layer="检索层",
        purpose="基于语义向量的召回，依赖 embedding。",
        expected_parents=("qa.retrieve",),
        optional=True,
    ),
    StageMeta(
        name="provider.embedding",
        label="向量化服务",
        layer="检索层",
        purpose="调用外部 embedding 接口把文本转成向量。",
        expected_parents=("retrieval.vector",),
        optional=True,
    ),
    StageMeta(
        name="retrieval.fusion",
        label="检索融合",
        layer="检索层",
        purpose="用 RRF 融合关键词与向量候选。",
        expected_parents=("qa.retrieve",),
        optional=True,
    ),
    StageMeta(
        name="qa.rerank",
        label="精排",
        layer="检索层",
        purpose="对候选文档做精排并截断到 top_k。",
        expected_parents=("qa.ask",),
    ),
    StageMeta(
        name="provider.rerank",
        label="外部精排服务",
        layer="检索层",
        purpose="调用 rerank 接口重新打分。",
        expected_parents=("qa.rerank",),
        optional=True,
    ),
    StageMeta(
        name="qa.generate",
        label="受控生成",
        layer="生成层",
        purpose="编排拒答判定、LLM 生成与引用对齐。",
        expected_parents=("qa.ask",),
    ),
    StageMeta(
        name="generation.refusal_check",
        label="检索前拒答判定",
        layer="生成层",
        purpose="无有效证据时直接拒答，避免编造。",
        expected_parents=("qa.generate",),
    ),
    StageMeta(
        name="generation.llm",
        label="大模型生成",
        layer="生成层",
        purpose="组装提示词并调用聊天模型。",
        expected_parents=("qa.generate",),
        optional=True,
    ),
    StageMeta(
        name="provider.chat",
        label="聊天模型接口",
        layer="生成层",
        purpose="外部 /chat/completions 调用；拒答链路不调用 LLM，允许未触发。",
        expected_parents=("generation.llm",),
        optional=True,
    ),
    StageMeta(
        name="generation.refusal_check_answer",
        label="答案拒答复检",
        layer="生成层",
        purpose="检测模型输出是否属于无依据答复。",
        expected_parents=("qa.generate",),
        optional=True,
    ),
    StageMeta(
        name="generation.citations",
        label="引用对齐",
        layer="生成层",
        purpose="把答案中的编号映射到检索证据。",
        expected_parents=("qa.generate",),
        optional=True,
    ),
    StageMeta(
        name="qa.persist_session",
        label="会话落库",
        layer="会话层",
        purpose="把本轮问答写入会话历史。",
        expected_parents=("qa.ask",),
        optional=True,
    ),
    _AUDIT_RECORD,
)

INGEST_CHAIN: tuple[StageMeta, ...] = (
    _HTTP_REQUEST,
    StageMeta(
        name="ingest.load",
        label="文档加载",
        layer="接入层",
        purpose="解析上传文件为纯文本。",
        expected_parents=("http.request",),
    ),
    StageMeta(
        name="ingest.chunk",
        label="文档切分",
        layer="接入层",
        purpose="按策略切分文本并生成片段。",
        expected_parents=("ingest.load",),
    ),
    StageMeta(
        name="ingest.index",
        label="写入索引",
        layer="索引层",
        purpose="把片段写入关键词/向量索引。",
        expected_parents=("ingest.chunk",),
    ),
    StageMeta(
        name="index.rebuild",
        label="索引重建",
        layer="索引层",
        purpose="重建语料库索引；接入链路可选，重建请求必选。",
        expected_parents=("http.request",),
    ),
    _AUDIT_RECORD,
)

CHAIN_BY_KIND: dict[str, tuple[StageMeta, ...]] = {
    "qa": QA_CHAIN,
    "ingest": INGEST_CHAIN,
    "rebuild": INGEST_CHAIN,
}

# 流程图：每个 FlowStep 是一行，branches 内为顺序分支；多分支表示并行执行段。
QA_FLOW: tuple[FlowStep, ...] = (
    FlowStep("入口", (("http.request",),)),
    FlowStep("编排", (("qa.ask",),)),
    FlowStep("上下文", (("qa.history",),), "可选"),
    FlowStep("安全", (("qa.authorize",),)),
    FlowStep("混合检索", (("qa.retrieve",),)),
    FlowStep(
        "并行召回",
        (
            ("retrieval.bm25",),
            ("retrieval.vector", "provider.embedding"),
        ),
        "分支",
    ),
    FlowStep("召回融合", (("retrieval.fusion",),)),
    FlowStep("精排", (("qa.rerank", "provider.rerank"),)),
    FlowStep("受控生成", (("qa.generate",),)),
    FlowStep(
        "生成流水线",
        (
            (
                "generation.refusal_check",
                "generation.llm",
                "provider.chat",
                "generation.refusal_check_answer",
                "generation.citations",
            ),
        ),
    ),
    FlowStep("会话", (("qa.persist_session",),), "可选"),
    FlowStep("旁路", (("audit.record",),), "审计可多次"),
)

INGEST_FLOW: tuple[FlowStep, ...] = (
    FlowStep("入口", (("http.request",),)),
    FlowStep("加载", (("ingest.load",),)),
    FlowStep("切分", (("ingest.chunk",),)),
    FlowStep("写入索引", (("ingest.index",),)),
    FlowStep("索引重建", (("index.rebuild",),), "单独请求触发"),
    FlowStep("旁路", (("audit.record",),), "审计可多次"),
)

FLOW_BY_KIND: dict[str, tuple[FlowStep, ...]] = {
    "qa": QA_FLOW,
    "ingest": INGEST_FLOW,
    "rebuild": INGEST_FLOW,
}

STAGE_META: dict[str, StageMeta] = {}
for _stage in (*QA_CHAIN, *INGEST_CHAIN):
    STAGE_META.setdefault(_stage.name, _stage)
del _stage


def _chain_order() -> tuple[str, ...]:
    names: list[str] = []
    for meta in (*QA_CHAIN, *INGEST_CHAIN):
        if meta.name not in names:
            names.append(meta.name)
    return tuple(names)


_CHAIN_ORDER = _chain_order()

_STAGE_STATUS_TEXT = {
    "ok": "正常",
    "slow": "慢",
    "error": "错误",
    "missing": "未触发",
    "optional": "未触发（可选）",
    "idle": "—",
}

_STATUS_RANK = {"ok": 0, "slow": 1, "error": 2}

_SESSION_MESSAGES = re.compile(r"^/api/v1/qa/sessions/[^/]+/messages$")


def stage_meta(name: str) -> StageMeta:
    """按 span 名查元数据；未登记时合成中性的占位元数据。"""
    key = str(name or "")
    existing = STAGE_META.get(key)
    if existing is not None:
        return existing
    return StageMeta(name=key, label=key, layer="未登记", purpose="")


def get_stage_meta(name: str) -> StageMeta:
    return stage_meta(name)


# ---------------------------------------------------------------------------
# 数据整形
# ---------------------------------------------------------------------------


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _local_time(value: str) -> str:
    if not value:
        return ""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return str(value)


def _normalize_route(route: str) -> str:
    path = str(route or "").strip()
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return path


def _is_health_path(path: str) -> bool:
    return path in {"/healthz", "/health"} or path.startswith("/api/v1/health")


def classify_route(route: str, method: str) -> tuple[str, str]:
    """把 HTTP 路由归为链路类型并给出中文标题。"""
    path = _normalize_route(route)
    verb = str(method or "").strip().upper()
    if verb == "POST" and (
        path in {"/api/v1/qa/ask", "/api/v1/qa/stream"}
        or _SESSION_MESSAGES.match(path) is not None
    ):
        return "qa", "问答请求"
    if verb == "POST" and path in {
        "/api/v1/documents",
        "/api/v1/documents/async",
    }:
        return "ingest", "文档接入"
    if verb == "POST" and path == "/api/v1/index/rebuild":
        return "rebuild", "索引重建"
    if verb == "DELETE" and (
        path == "/api/v1/documents" or path.startswith("/api/v1/documents/")
    ):
        return "delete", "文档删除"
    if verb == "GET" and not path.startswith("/api/v1/monitor") and not _is_health_path(path):
        return "query", "查询请求"
    return "other", "其他请求"


def trace_rows(traces: Sequence[Mapping[str, Any]] | None) -> list[TraceRow]:
    """最近链路列表 → 人性化行；保持输入顺序。"""
    if not traces:
        return []
    rows: list[TraceRow] = []
    for item in traces:
        if not isinstance(item, Mapping):
            continue
        raw_attributes = item.get("attributes")
        attributes = dict(raw_attributes) if isinstance(raw_attributes, Mapping) else {}
        route = str(attributes.get("route") or attributes.get("path") or "—")
        method = str(attributes.get("method") or "").strip().upper()
        kind, title = classify_route(route, method)
        started_at = str(item.get("started_at") or "")
        status = str(item.get("status") or "ok")
        slow = bool(item.get("slow"))
        try:
            status_code = int(attributes.get("status_code"))
        except (TypeError, ValueError):
            status_code = None
        if status == "error" or (status_code is not None and status_code >= 500):
            status_label = "失败"
        elif status_code is not None and 400 <= status_code < 500:
            # 401/403/404/429 是拒绝/鉴权/限流信号，不能显示为「正常」。
            status_label = "客户端错误"
        else:
            status_label = "慢" if slow else "正常"
        rows.append(
            TraceRow(
                trace_id=str(item.get("trace_id") or ""),
                name=str(item.get("name") or ""),
                kind=kind,
                title=title,
                route=route,
                method=method,
                started_at=started_at,
                started_local=_local_time(started_at),
                status=status,
                status_label=status_label,
                duration_ms=_as_float(item.get("duration_ms")),
                slow=slow,
                span_count=int(_as_float(item.get("span_count"))),
                attributes=attributes,
            )
        )
    return rows


def _span_row(item: Mapping[str, Any]) -> SpanRow:
    raw_parent = item.get("parent_id")
    raw_attributes = item.get("attributes")
    return SpanRow(
        span_id=str(item.get("span_id") or ""),
        parent_id=str(raw_parent) if raw_parent else "",
        name=str(item.get("name") or ""),
        status=str(item.get("status") or ""),
        error=str(item.get("error") or ""),
        depth=0,
        start_ms=_as_float(item.get("start_ms")),
        duration_ms=_as_float(item.get("duration_ms")),
        attributes=dict(raw_attributes) if isinstance(raw_attributes, Mapping) else {},
    )


def _span_order(row: SpanRow) -> tuple[float, str]:
    return row.start_ms, row.name


def flatten_spans(spans: Sequence[Mapping[str, Any]] | None) -> list[SpanRow]:
    """按 parent_id 建树并 DFS 先序展开，depth 从 0 开始。"""
    if not spans:
        return []
    rows = [_span_row(item) for item in spans if isinstance(item, Mapping)]
    if not rows:
        return []

    by_id: dict[str, SpanRow] = {}
    for row in rows:
        if row.span_id and row.span_id not in by_id:
            by_id[row.span_id] = row

    children: dict[str, list[SpanRow]] = defaultdict(list)
    roots: list[SpanRow] = []
    for row in rows:
        parent = row.parent_id
        if parent and parent != row.span_id and parent in by_id:
            children[parent].append(row)
        elif not parent or parent not in by_id:
            roots.append(row)

    for bucket in children.values():
        bucket.sort(key=_span_order)
    roots.sort(key=_span_order)

    ordered: list[SpanRow] = []
    visited: set[str | int] = set()

    def key_of(row: SpanRow) -> str | int:
        return row.span_id or id(row)

    def walk(start: SpanRow) -> None:
        stack: list[tuple[SpanRow, int]] = [(start, 0)]
        while stack:
            node, depth = stack.pop()
            key = key_of(node)
            if key in visited:
                continue
            visited.add(key)
            ordered.append(replace(node, depth=depth))
            if node.span_id:
                for child in reversed(children.get(node.span_id, ())):
                    stack.append((child, depth + 1))

    for root in roots:
        walk(root)
    for row in sorted(rows, key=_span_order):
        if key_of(row) not in visited:
            visited.add(key_of(row))
            ordered.append(replace(row, depth=0))
    return ordered


def missing_stages(
    kind: str, seen_names: Sequence[str] | set[str] | None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """按链路顺序返回（必选缺失，可选缺失）。"""
    kind_key = str(kind or "").strip().lower()
    chain = CHAIN_BY_KIND.get(kind_key)
    if chain is None:
        return (), ()
    seen = {str(name) for name in (seen_names or ())}
    required: list[str] = []
    optional: list[str] = []
    for meta in chain:
        if meta.name in seen:
            continue
        is_optional = meta.optional or (
            meta.name == "index.rebuild" and kind_key == "ingest"
        )
        if is_optional:
            optional.append(meta.name)
        else:
            required.append(meta.name)
    return tuple(required), tuple(optional)


def build_waterfall(
    spans: Sequence[Mapping[str, Any]] | None,
    slow_ms: int,
    total_ms: float | None = None,
    min_width_pct: float = 0.8,
) -> Waterfall:
    """把 span 列表转换为瀑布条：按 start_ms 定位、duration_ms 定宽。"""
    rows = flatten_spans(spans)
    root = rows[0] if rows else None
    root_attributes = root.attributes if root is not None else {}
    route = str(root_attributes.get("route") or root_attributes.get("path") or "")
    method = str(root_attributes.get("method") or "")
    kind, _title = classify_route(route, method)

    if not rows:
        required, optional = missing_stages(kind, ())
        return Waterfall(
            kind=kind,
            total_ms=0.0,
            bars=(),
            slowest_span=None,
            error_count=0,
            slow_count=0,
            required_missing=required,
            optional_missing=optional,
        )

    max_end = max(row.start_ms + row.duration_ms for row in rows)
    max_duration = max(row.duration_ms for row in rows)
    raw_total = max(_as_float(total_ms), max_end, max_duration)
    denom = raw_total if raw_total > 0 else 1.0
    slow_limit = int(slow_ms or 0)

    candidates = [row for row in rows if row.depth > 0]
    slowest = (
        min(candidates, key=lambda row: (-row.duration_ms, row.start_ms, row.name))
        if candidates
        else None
    )

    bars: list[WaterfallBar] = []
    error_count = 0
    slow_count = 0
    for row in rows:
        offset = min(100.0, max(0.0, row.start_ms / denom * 100.0))
        width = min(
            max(float(min_width_pct), row.duration_ms / denom * 100.0),
            100.0 - offset,
        )
        width = max(0.0, width)
        is_slow = (
            row.depth > 0 and slow_limit > 0 and row.duration_ms >= slow_limit
        )
        is_error = row.status == "error"
        is_slowest = row is slowest
        error_count += 1 if is_error else 0
        slow_count += 1 if is_slow else 0
        bars.append(
            WaterfallBar(
                span=row,
                offset_pct=offset,
                width_pct=width,
                is_slow=is_slow,
                is_error=is_error,
                is_slowest=is_slowest,
            )
        )

    required, optional = missing_stages(kind, {row.name for row in rows})
    return Waterfall(
        kind=kind,
        total_ms=raw_total,
        bars=tuple(bars),
        slowest_span=slowest,
        error_count=error_count,
        slow_count=slow_count,
        required_missing=required,
        optional_missing=optional,
    )


def extract_stage_metrics(snapshot: Mapping[str, Any] | None) -> list[StageMetric]:
    """从 metrics 快照连接出每个点位的分位数、调用数与错误数。"""
    if not isinstance(snapshot, Mapping):
        return []
    if "metrics" in snapshot:
        inner = snapshot.get("metrics")
        if not isinstance(inner, Mapping):
            return []
    else:
        inner = snapshot

    histograms = inner.get("histograms")
    counters = inner.get("counters")
    histograms = histograms if isinstance(histograms, (list, tuple)) else []
    counters = counters if isinstance(counters, (list, tuple)) else []

    stats: dict[str, dict[str, float]] = {}

    def entry_for(span: str) -> dict[str, float]:
        return stats.setdefault(
            span,
            {"count": 0.0, "error_count": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0},
        )

    for item in histograms:
        if not isinstance(item, Mapping):
            continue
        if item.get("name") != "finrag_span_duration_seconds":
            continue
        labels = item.get("labels")
        if not isinstance(labels, Mapping):
            continue
        span = labels.get("span")
        if not isinstance(span, str) or not span:
            continue
        entry = entry_for(span)
        entry["count"] = _as_float(item.get("count"))
        entry["p50"] = _as_float(item.get("p50_ms"))
        entry["p95"] = _as_float(item.get("p95_ms"))
        entry["p99"] = _as_float(item.get("p99_ms"))

    for item in counters:
        if not isinstance(item, Mapping):
            continue
        if item.get("name") != "finrag_span_total":
            continue
        labels = item.get("labels")
        if not isinstance(labels, Mapping):
            continue
        if labels.get("status") != "error":
            continue
        span = labels.get("span")
        if not isinstance(span, str) or not span:
            continue
        entry_for(span)["error_count"] += _as_float(item.get("value"))

    order_index = {name: index for index, name in enumerate(_CHAIN_ORDER)}
    known = sorted(
        (span for span in stats if span in order_index), key=order_index.__getitem__
    )
    unknown = sorted(span for span in stats if span not in order_index)

    result: list[StageMetric] = []
    for span in known:
        data = stats[span]
        meta = stage_meta(span)
        result.append(
            StageMetric(
                span=span,
                label=meta.label,
                layer=meta.layer,
                chain_index=order_index[span],
                count=int(data["count"]),
                error_count=int(data["error_count"]),
                p50_ms=float(data["p50"]),
                p95_ms=float(data["p95"]),
                p99_ms=float(data["p99"]),
                optional=meta.optional,
            )
        )
    base = len(_CHAIN_ORDER)
    for offset, span in enumerate(unknown):
        data = stats[span]
        meta = stage_meta(span)
        result.append(
            StageMetric(
                span=span,
                label=meta.label,
                layer=meta.layer,
                chain_index=base + offset,
                count=int(data["count"]),
                error_count=int(data["error_count"]),
                p50_ms=float(data["p50"]),
                p95_ms=float(data["p95"]),
                p99_ms=float(data["p99"]),
                optional=meta.optional,
            )
        )
    return result


def span_status_map(
    spans: Sequence[Mapping[str, Any]] | None, slow_ms: int
) -> dict[str, str]:
    """按 span 名汇总状态（错误 > 慢 > 正常），供流程图叠加。"""
    result: dict[str, str] = {}
    for row in flatten_spans(spans):
        if row.status == "error":
            status = "error"
        elif row.depth > 0 and slow_ms > 0 and row.duration_ms >= slow_ms:
            status = "slow"
        else:
            status = "ok"
        current = result.get(row.name)
        if current is None or _STATUS_RANK[status] > _STATUS_RANK[current]:
            result[row.name] = status
    return result


def stage_overlay(
    spans: Sequence[Mapping[str, Any]] | None,
    slow_ms: int,
    waterfall: Waterfall,
) -> dict[str, str]:
    """流程图叠加状态：已见节点 + 本链路缺失/可选节点。"""
    overlay = span_status_map(spans, slow_ms)
    overlay.update({name: "missing" for name in waterfall.required_missing})
    overlay.update({name: "optional" for name in waterfall.optional_missing})
    return overlay


# ---------------------------------------------------------------------------
# 展示行（中文列名）
# ---------------------------------------------------------------------------


def trace_table_rows(rows: Sequence[TraceRow]) -> list[dict[str, Any]]:
    return [
        {
            "类型": row.title,
            "路由": row.route,
            "开始时间": row.started_local,
            "耗时（毫秒）": round(row.duration_ms, 1),
            "状态": row.status_label,
            "是否慢": "是" if row.slow else "否",
            "点位数": row.span_count,
        }
        for row in rows
    ]


def metric_table_rows(metrics: Sequence[StageMetric]) -> list[dict[str, Any]]:
    return [
        {
            "点位": item.label,
            "span 名": item.span,
            "层": item.layer,
            "调用数": item.count,
            "错误数": item.error_count,
            "P50（毫秒）": round(item.p50_ms, 1),
            "P95（毫秒）": round(item.p95_ms, 1),
            "P99（毫秒）": round(item.p99_ms, 1),
            "可选": "是" if item.optional else "否",
        }
        for item in metrics
    ]


def metric_chart_rows(metrics: Sequence[StageMetric]) -> list[dict[str, Any]]:
    return [
        {"点位": item.label, "P95（毫秒）": round(item.p95_ms, 1)}
        for item in metrics
    ]


def glossary_rows() -> list[dict[str, str]]:
    return [
        {
            "中文名": meta.label,
            "span 名": meta.name,
            "层": meta.layer,
            "作用": meta.purpose,
        }
        for meta in STAGE_META.values()
    ]


HELP_MARKDOWN = """#### 怎么看 / 排查指引

- 流程图中金色节点=正常，亮金=慢，红色=错误，灰色虚线=必选节点未触发，蓝色虚线=可选节点未触发。
- 无数据：确认 API 已设置 `FINRAG_MONITORING_ENABLE=true`；
  低采样环境可带 `X-FinRAG-Trace: 1` 强制采样。
- 节点缺失：embedding / rerank / LLM 关闭时可选节点未触发属正常；
  必选节点缺失说明请求未走到该段。
- 错误：看瀑布红色条与悬停属性，再用同一个 `X-Trace-Id` 检索 API 日志。
- 慢：对照慢阈值与节点 P95，优先排查最慢节点及其外部 provider 调用。
"""


# ---------------------------------------------------------------------------
# HTML 构建
# ---------------------------------------------------------------------------


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def monitor_css() -> str:
    """深空金环 / 晨光冰蓝双模式卡片样式；所有选择器限定在 .fsm- 前缀下。"""
    return """<style>
.fsm-chain-group {
  color: light-dark(#2F608F, #8FB7D9); font-size: 1.05rem; font-weight: 600; margin: 18px 0 8px;
}
.fsm-flow {
  background: light-dark(#FFFFFF, #111A2B);
  border: 1px solid light-dark(rgba(47, 96, 143, 0.25), rgba(147, 160, 184, 0.28));
  border-radius: 12px; padding: 14px 16px; color: light-dark(#33404F, #D7DEEA);
}
.fsm-flow-step {
  display: grid; grid-template-columns: 92px minmax(0, 1fr);
  gap: 12px; align-items: start;
}
.fsm-flow-body { min-width: 0; }
.fsm-flow-label {
  color: light-dark(#2F608F, #8FB7D9); font-size: 0.75rem; letter-spacing: 0.05em;
  text-align: right; padding-top: 12px; line-height: 1.3;
}
.fsm-flow-note {
  display: block; color: light-dark(#5A6575, #93A0B8); font-size: 0.68rem; margin-top: 2px;
}
.fsm-flow-step--arrow { align-items: center; }
.fsm-flow-arrow {
  color: light-dark(#2F608F, #8FB7D9); font-size: 1rem; line-height: 1; padding: 3px 0 3px 4px;
}
.fsm-flow-line {
  display: flex; flex-wrap: wrap; gap: 8px; align-items: stretch;
}
.fsm-flow-arrow-right {
  color: light-dark(#2F608F, #8FB7D9); align-self: center; font-size: 0.95rem;
}
.fsm-flow-branches {
  border-left: 2px solid light-dark(rgba(47, 96, 143, 0.30), rgba(143, 183, 217, 0.35));
  padding-left: 12px; margin-left: 2px;
  display: flex; flex-direction: column; gap: 8px;
}
.fsm-flow-branch { position: relative; }
.fsm-flow-branch::before {
  content: ""; position: absolute; left: -12px; top: 50%;
  width: 10px;
  border-top: 1px solid light-dark(rgba(47, 96, 143, 0.30), rgba(143, 183, 217, 0.35));
}
.fsm-flow-node {
  flex: 1 1 168px; min-width: 158px;
  background: light-dark(#FBFCFE, #0B1220);
  border: 1px solid light-dark(rgba(47, 96, 143, 0.25), rgba(147, 160, 184, 0.4));
  border-radius: 10px; padding: 8px 10px; color: light-dark(#33404F, #D7DEEA);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.fsm-flow-node--ok {
  border-color: light-dark(#2F608F, #8FB7D9);
  box-shadow: inset 3px 0 0 light-dark(#2F608F, #8FB7D9);
}
.fsm-flow-node--slow {
  border-color: light-dark(#8A611F, #F4D68C);
  box-shadow: 0 0 0 1px light-dark(#8A611F, #F4D68C) inset,
    inset 3px 0 0 light-dark(#8A611F, #F4D68C);
}
.fsm-flow-node--error {
  border-color: light-dark(#B3261E, #E57373);
  box-shadow: inset 3px 0 0 light-dark(#B3261E, #E57373);
}
.fsm-flow-node--missing {
  border-style: dashed; border-color: light-dark(rgba(90, 101, 117, 0.55), #93A0B8);
}
.fsm-flow-node--optional { border-style: dashed; border-color: light-dark(#2F608F, #8FB7D9); }
.fsm-flow-node--idle {
  border-color: light-dark(rgba(47, 96, 143, 0.18), rgba(147, 160, 184, 0.35));
}
.fsm-flow-node-head {
  display: flex; justify-content: space-between; gap: 8px; align-items: baseline;
}
.fsm-flow-node-label { color: light-dark(#2F608F, #8FB7D9); font-weight: 600; font-size: 0.9rem; }
.fsm-flow-node-status {
  color: light-dark(#5A6575, #93A0B8); font-size: 0.7rem; white-space: nowrap;
}
.fsm-flow-node--ok .fsm-flow-node-status { color: light-dark(#2F608F, #8FB7D9); }
.fsm-flow-node--slow .fsm-flow-node-status { color: light-dark(#8A611F, #F4D68C); }
.fsm-flow-node--slow .fsm-flow-node-label { color: light-dark(#8A611F, #F4D68C); }
.fsm-flow-node--error .fsm-flow-node-label { color: light-dark(#B3261E, #E57373); }
.fsm-flow-node--error .fsm-flow-node-status { color: light-dark(#B3261E, #E57373); }
.fsm-flow-node-name {
  color: light-dark(#2F608F, #8FB7D9); font-family: Consolas, monospace; font-size: 0.72rem;
  margin-top: 2px;
}
.fsm-flow-node-purpose {
  color: light-dark(#5A6575, #93A0B8); font-size: 0.74rem; line-height: 1.35; margin-top: 4px;
}
.fsm-waterfall {
  background: light-dark(#FFFFFF, #111A2B);
  border: 1px solid light-dark(rgba(47, 96, 143, 0.25), rgba(147, 160, 184, 0.28));
  border-radius: 12px; padding: 12px 14px;
}
.fsm-wf-summary {
  display: flex; flex-wrap: wrap; gap: 8px 18px; color: light-dark(#5A6575, #93A0B8);
  font-size: 0.82rem; margin-bottom: 10px;
}
.fsm-wf-summary strong { color: light-dark(#2F608F, #8FB7D9); }
.fsm-wf-row {
  --fsm-depth: 0; display: grid;
  grid-template-columns: minmax(190px, 280px) 92px minmax(220px, 1fr);
  gap: 10px; align-items: center; padding: 4px 0;
  border-top: 1px solid light-dark(rgba(47, 96, 143, 0.12), rgba(147, 160, 184, 0.12));
}
.fsm-wf-name {
  color: light-dark(#2F608F, #8FB7D9); font-family: Consolas, monospace; font-size: 0.8rem;
  padding-left: calc(var(--fsm-depth, 0) * 18px);
}
.fsm-wf-status { color: light-dark(#5A6575, #93A0B8); font-size: 0.72rem; margin-left: 6px; }
.fsm-wf-dur { color: light-dark(#2F608F, #8FB7D9); font-size: 0.78rem; text-align: right; }
.fsm-wf-track {
  position: relative; height: 20px; background: light-dark(#EEF2F6, #0B1220);
  border-radius: 6px; overflow: hidden;
}
.fsm-wf-bar {
  position: absolute; top: 3px; height: 14px; min-width: 3px;
  border-radius: 4px; color: light-dark(#FFFFFF, #0B1220); font-size: 0.68rem;
  line-height: 14px; padding: 0 5px; overflow: hidden;
  white-space: nowrap; cursor: default;
}
.fsm-wf-bar--ok {
  background: light-dark(#2F608F, #8FB7D9);
}
.fsm-wf-bar--slow {
  background: light-dark(#8A611F, #F4D68C);
  outline: 2px solid light-dark(#6F4B10, #E3B353);
}
.fsm-wf-bar--error { background: light-dark(#B3261E, #E57373); }
.fsm-wf-bar--missing {
  background: transparent;
  border: 1px dashed light-dark(rgba(90, 101, 117, 0.55), #93A0B8);
  color: light-dark(#5A6575, #93A0B8);
}
.fsm-wf-badge {
  display: inline-block; border-radius: 4px; font-size: 0.68rem;
  padding: 0 5px; margin-left: 6px; vertical-align: 1px;
}
.fsm-wf-badge--slowest {
  background: light-dark(#6F4B10, #F4D68C); color: light-dark(#FFFFFF, #0B1220);
}
.fsm-wf-badge--slow {
  border: 1px solid light-dark(#8A611F, #E3B353); color: light-dark(#8A611F, #F4D68C);
}
.fsm-wf-badge--error {
  background: light-dark(#B3261E, #E57373); color: light-dark(#FFFFFF, #0B1220);
}
.fsm-wf-missing {
  color: light-dark(#5A6575, #93A0B8);
  border: 1px dashed light-dark(rgba(90, 101, 117, 0.55), #93A0B8); border-radius: 8px;
  padding: 8px 10px; margin-top: 10px; font-size: 0.78rem;
}
.fsm-empty { color: light-dark(#5A6575, #93A0B8); padding: 18px 8px; text-align: center; }
</style>"""


def _coerce_flow(flow: Any) -> tuple[FlowStep, ...]:
    if isinstance(flow, str):
        return FLOW_BY_KIND.get(flow.strip().lower(), ())
    if not flow:
        return ()
    return tuple(step for step in flow if isinstance(step, FlowStep))


def _flow_node(meta: StageMeta, raw_status: str | None) -> str:
    status = str(raw_status or "idle").strip().lower()
    if status not in _STAGE_STATUS_TEXT:
        status = "idle"
    status_text = _STAGE_STATUS_TEXT[status]
    title = "&#10;".join(
        (
            f"span: {_escape(meta.name)}",
            f"层: {_escape(meta.layer)}",
            f"作用: {_escape(meta.purpose or '—')}",
            f"状态: {_escape(status_text)}",
        )
    )
    return (
        f'<div class="fsm-flow-node fsm-flow-node--{status}" data-span="{_escape(meta.name)}" '
        f'data-status="{status}" tabindex="0" title="{title}">'
        '<div class="fsm-flow-node-head">'
        f'<span class="fsm-flow-node-label">{_escape(meta.label)}</span>'
        f'<span class="fsm-flow-node-status">{_escape(status_text)}</span></div>'
        f'<div class="fsm-flow-node-name">{_escape(meta.name)}</div>'
        f'<div class="fsm-flow-node-purpose">{_escape(meta.purpose or "—")}</div>'
        "</div>"
    )


def _flow_line(names: Sequence[str], statuses: Mapping[str, str]) -> str:
    parts: list[str] = []
    for index, name in enumerate(names):
        if index:
            parts.append(
                '<span class="fsm-flow-arrow-right" aria-hidden="true">→</span>'
            )
        parts.append(_flow_node(stage_meta(name), statuses.get(name)))
    return '<div class="fsm-flow-line">' + "".join(parts) + "</div>"


def _flow_step_html(step: FlowStep, statuses: Mapping[str, str]) -> str:
    note = (
        f'<span class="fsm-flow-note">{_escape(step.note)}</span>' if step.note else ""
    )
    label = f'<div class="fsm-flow-label">{_escape(step.label)}{note}</div>'
    if len(step.branches) == 1:
        body = _flow_line(step.branches[0], statuses)
    else:
        lines = "".join(
            f'<div class="fsm-flow-branch">{_flow_line(branch, statuses)}</div>'
            for branch in step.branches
        )
        body = f'<div class="fsm-flow-branches">{lines}</div>'
    return (
        f'<div class="fsm-flow-step">{label}'
        f'<div class="fsm-flow-body">{body}</div></div>'
    )


def chain_flow_html(
    flow: Sequence[FlowStep] | str | None,
    status_by_span: Mapping[str, str] | None = None,
) -> str:
    """把一条链路渲染为自上而下的流程图；未知状态按 idle 处理。"""
    steps = _coerce_flow(flow)
    statuses = status_by_span or {}
    parts: list[str] = []
    for index, step in enumerate(steps):
        if index:
            parts.append(
                '<div class="fsm-flow-step fsm-flow-step--arrow"><div></div>'
                '<div class="fsm-flow-arrow" aria-hidden="true">↓</div></div>'
            )
        parts.append(_flow_step_html(step, statuses))
    return f'<div class="fsm-flow">{"".join(parts)}</div>'


def chain_flows_html(
    status_by_span: Mapping[str, str] | None = None, kind: str = ""
) -> str:
    """两条规范链路流程图；仅 kind 匹配的链路叠加状态，另一张保持 idle。"""
    kind_key = str(kind or "").strip().lower()
    qa_statuses = status_by_span if kind_key == "qa" else None
    ingest_statuses = status_by_span if kind_key in {"ingest", "rebuild"} else None
    return (
        '<div class="fsm-chain-group">问答链路</div>'
        + chain_flow_html(QA_FLOW, qa_statuses)
        + '<div class="fsm-chain-group">接入 / 索引链路</div>'
        + chain_flow_html(INGEST_FLOW, ingest_statuses)
    )


def _bar_html(bar: WaterfallBar) -> str:
    span = bar.span
    if bar.is_error:
        status = "error"
    elif bar.is_slow:
        status = "slow"
    else:
        status = "ok"
    status_text = {"ok": "正常", "slow": "慢", "error": "错误"}[status]
    badges = ""
    if bar.is_slowest:
        badges += '<span class="fsm-wf-badge fsm-wf-badge--slowest">最慢</span>'
    if bar.is_slow:
        badges += '<span class="fsm-wf-badge fsm-wf-badge--slow">慢</span>'
    if bar.is_error:
        badges += '<span class="fsm-wf-badge fsm-wf-badge--error">错误</span>'
    tooltip = [
        f"span: {_escape(span.name)}",
        f"状态: {_escape(status_text)}",
        f"耗时: {span.duration_ms:.1f} ms",
    ]
    if span.error:
        tooltip.append(f"错误: {_escape(span.error)}")
    for key, value in span.attributes.items():
        tooltip.append(f"{_escape(key)}: {_escape(value)}")
    title = "&#10;".join(tooltip)
    depth = max(0, int(span.depth))
    return (
        f'<div class="fsm-wf-row" style="--fsm-depth:{depth}">'
        f'<div class="fsm-wf-name">{_escape(span.name)}{badges}'
        f'<span class="fsm-wf-status">{_escape(status_text)}</span></div>'
        f'<div class="fsm-wf-dur">{span.duration_ms:.1f} ms</div>'
        f'<div class="fsm-wf-track">'
        f'<div class="fsm-wf-bar fsm-wf-bar--{status}" tabindex="0" '
        f'style="left:{bar.offset_pct:.2f}%;width:{bar.width_pct:.2f}%" '
        f'title="{title}">{_escape(status_text)} · {span.duration_ms:.1f} ms</div>'
        "</div></div>"
    )


def waterfall_html(waterfall: Waterfall | None) -> str:
    """单链路瀑布 HTML；空数据输出灰色空态。"""
    if waterfall is None or not waterfall.bars:
        return '<div class="fsm-waterfall"><div class="fsm-empty">无阶段数据</div></div>'

    slowest = waterfall.slowest_span
    slowest_text = (
        f"{slowest.name}（{slowest.duration_ms:.1f} ms）" if slowest is not None else "—"
    )
    summary = (
        '<div class="fsm-wf-summary">'
        '<span class="fsm-wf-summary-item">总耗时 '
        f"<strong>{waterfall.total_ms:.1f} ms</strong></span>"
        '<span class="fsm-wf-summary-item">最慢点位 '
        f"<strong>{_escape(slowest_text)}</strong></span>"
        '<span class="fsm-wf-summary-item">错误 '
        f"<strong>{waterfall.error_count}</strong></span>"
        '<span class="fsm-wf-summary-item">慢点位 '
        f"<strong>{waterfall.slow_count}</strong></span>"
        "</div>"
    )
    rows = "".join(_bar_html(bar) for bar in waterfall.bars)
    missing_parts: list[str] = []
    if waterfall.required_missing:
        missing_parts.append(
            "必选缺失：" + "、".join(_escape(name) for name in waterfall.required_missing)
        )
    if waterfall.optional_missing:
        missing_parts.append(
            "可选未触发："
            + "、".join(f"{_escape(name)}（可选）" for name in waterfall.optional_missing)
        )
    missing = (
        f'<div class="fsm-wf-missing">{"；".join(missing_parts)}</div>'
        if missing_parts
        else ""
    )
    return f'<div class="fsm-waterfall">{summary}{rows}{missing}</div>'
