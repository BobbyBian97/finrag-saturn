"""链路监控可视化纯逻辑单测：数据整形、缺失判定、指标联接与 HTML 构建。

全部针对 `finrag_saturn.ui.monitor_view` 的公开接口，不依赖 Streamlit，
也不 mock 内部细节；断言信息带上下文，失败时可直接定位。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from finrag_saturn.ui.monitor_view import (
    CHAIN_BY_KIND,
    FLOW_BY_KIND,
    INGEST_CHAIN,
    INGEST_FLOW,
    QA_CHAIN,
    QA_FLOW,
    STAGE_META,
    FlowStep,
    StageMeta,
    build_waterfall,
    chain_flow_html,
    chain_flows_html,
    classify_route,
    extract_stage_metrics,
    flatten_spans,
    missing_stages,
    monitor_css,
    trace_rows,
    waterfall_html,
)

MONITOR_VIEW_SOURCE = (
    Path(__file__).resolve().parents[1] / "src" / "finrag_saturn" / "ui" / "monitor_view.py"
)


# ---------------------------------------------------------------------------
# 测试辅助
# ---------------------------------------------------------------------------


def _span(
    span_id: str,
    name: str,
    start_ms: float = 0.0,
    duration_ms: float = 1.0,
    *,
    parent_id: str | None = None,
    status: str = "ok",
    error: str | None = None,
    attributes: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "span_id": span_id,
        "parent_id": parent_id,
        "name": name,
        "start_ms": start_ms,
        "duration_ms": duration_ms,
        "status": status,
        "error": error,
        "attributes": attributes or {},
    }


def _qa_spans() -> list[dict[str, object]]:
    """根 400ms、qa.ask 200ms、qa.retrieve 0ms 的最小问答链路。"""
    return [
        _span(
            "root",
            "http.request",
            0,
            400,
            attributes={"route": "/api/v1/qa/ask", "method": "POST"},
        ),
        _span("ask", "qa.ask", 10, 200, parent_id="root"),
        _span("retrieve", "qa.retrieve", 15, 0, parent_id="ask", status="error"),
    ]


def _metric_snapshot() -> dict[str, object]:
    return {
        "gauges": [{"name": "finrag_inflight_requests", "labels": {}, "value": 1}],
        "histograms": [
            {
                "name": "finrag_span_duration_seconds",
                "labels": {"span": "qa.ask"},
                "count": 10,
                "p50_ms": 5.5,
                "p95_ms": 20.0,
                "p99_ms": 50.0,
            },
            {
                "name": "finrag_span_duration_seconds",
                "labels": {"span": "qa.authorize"},
                "count": 3,
                "p50_ms": 1.0,
            },
            {
                "name": "finrag_span_duration_seconds",
                "labels": {"span": "zzz.custom"},
                "count": 2,
                "p95_ms": 9.0,
            },
            {
                "name": "finrag_span_duration_seconds",
                "labels": {"span": "aaa.custom"},
                "count": 1,
                "p99_ms": 7.0,
            },
            {
                "name": "other_histogram",
                "labels": {"span": "qa.ask"},
                "count": 99,
                "p50_ms": 99.0,
            },
        ],
        "counters": [
            {
                "name": "finrag_span_total",
                "labels": {"span": "qa.ask", "status": "error"},
                "value": 2,
            },
            {
                "name": "finrag_span_total",
                "labels": {"span": "qa.ask", "status": "ok"},
                "value": 8,
            },
            {
                "name": "other_counter",
                "labels": {"span": "qa.ask", "status": "error"},
                "value": 99,
            },
        ],
    }


# ---------------------------------------------------------------------------
# flatten_spans
# ---------------------------------------------------------------------------


def test_flatten_spans_nested_preorder_and_sibling_order() -> None:
    """乱序输入也应按 parent_id 建树、兄弟按 (start_ms, name) 排序并先序展开。"""
    spans = [
        _span("s1a", "qa.authorize", 6, 5, parent_id="s1"),
        _span("s2", "qa.generate", 20, 10, parent_id="root"),
        _span("root", "http.request", 0, 100),
        _span("s1b", "qa.retrieve", 6, 40, parent_id="s1"),
        _span("s1", "qa.ask", 5, 80, parent_id="root"),
    ]
    rows = flatten_spans(spans)
    assert [row.name for row in rows] == [
        "http.request",
        "qa.ask",
        "qa.authorize",
        "qa.retrieve",
        "qa.generate",
    ], "DFS 先序或兄弟排序不符合预期"
    assert [row.depth for row in rows] == [0, 1, 2, 2, 1], "depth 计算不符合预期"


def test_flatten_spans_orphan_cycle_and_self_parent() -> None:
    """孤儿、双节点环、自指环都按根补齐且不重复。"""
    spans = [
        _span("root", "http.request", 0, 10),
        _span("orphan", "zzz.orphan", 0, 2, parent_id="ghost"),
        _span("orphan_child", "orphan.child", 0, 1, parent_id="orphan"),
        _span("cyc_a", "cycle.a", 1, 1, parent_id="cyc_b"),
        _span("cyc_b", "cycle.b", 2, 1, parent_id="cyc_a"),
        _span("self", "self.loop", 5, 1, parent_id="self"),
    ]
    rows = flatten_spans(spans)
    assert [row.name for row in rows] == [
        "http.request",
        "zzz.orphan",
        "orphan.child",
        "cycle.a",
        "cycle.b",
        "self.loop",
    ], "孤儿/环应按根深度 0 追加并按 (start_ms, name) 排序"
    assert [row.depth for row in rows] == [0, 0, 1, 0, 0, 0], "孤儿子节点 depth 或环节点 depth 错误"
    assert len({row.span_id for row in rows}) == len(rows) == 6, "补根过程出现重复节点"


def test_flatten_spans_empty_and_bad_entries() -> None:
    """空输入返回空列表；非映射条目跳过；缺字段按零值兜底。"""
    assert flatten_spans(None) == []
    assert flatten_spans([]) == []
    rows = flatten_spans([None, 42, {"name": "bare"}])  # type: ignore[list-item]
    assert len(rows) == 1, "非映射条目应被跳过"
    bare = rows[0]
    assert (bare.span_id, bare.parent_id, bare.depth) == ("", "", 0), "缺字段未按零值兜底"
    assert (bare.start_ms, bare.duration_ms) == (0.0, 0.0), "缺耗时字段未按 0 兜底"
    assert bare.attributes == {}, "缺 attributes 应兜底为空 dict"


# ---------------------------------------------------------------------------
# build_waterfall
# ---------------------------------------------------------------------------


def test_waterfall_offsets_widths_and_total() -> None:
    """offset 按 start 定位、width 按 duration 定宽，且永不超过 100%。"""
    waterfall = build_waterfall(_qa_spans(), 300)
    assert waterfall.total_ms == pytest.approx(400.0), "默认总时长应取 span 最大结束时间"
    bars = {bar.span.name: bar for bar in waterfall.bars}
    assert bars["http.request"].offset_pct == pytest.approx(0.0)
    assert bars["http.request"].width_pct == pytest.approx(100.0)
    assert bars["qa.ask"].offset_pct == pytest.approx(2.5)
    assert bars["qa.ask"].width_pct == pytest.approx(50.0)
    assert bars["qa.retrieve"].offset_pct == pytest.approx(3.75)
    assert bars["qa.retrieve"].width_pct == pytest.approx(0.8), "零耗时 span 应使用最小宽度"
    for bar in waterfall.bars:
        assert bar.offset_pct + bar.width_pct <= 100.0 + 1e-9, (
            f"{bar.span.name} 的 offset+width 超过 100%"
        )

    wider = build_waterfall(_qa_spans(), 300, total_ms=500)
    assert wider.total_ms == pytest.approx(500.0), "显式 total_ms 应被采用"
    wide_bars = {bar.span.name: bar for bar in wider.bars}
    assert wide_bars["http.request"].width_pct == pytest.approx(80.0)
    assert wide_bars["qa.ask"].offset_pct == pytest.approx(2.0)

    narrower = build_waterfall(_qa_spans(), 300, total_ms=10)
    assert narrower.total_ms == pytest.approx(400.0), "total_ms 小于实际跨度时应回退到最大结束时间"
    for bar in narrower.bars:
        assert bar.offset_pct + bar.width_pct <= 100.0 + 1e-9


def test_waterfall_zero_total_and_min_width() -> None:
    """全零耗时不得除零，且仍保留最小宽度。"""
    waterfall = build_waterfall(
        [_span("root", "http.request", 0, 0, attributes={"route": "/healthz", "method": "GET"})],
        100,
    )
    assert waterfall.total_ms == 0.0
    assert len(waterfall.bars) == 1
    assert waterfall.bars[0].offset_pct == pytest.approx(0.0)
    assert waterfall.bars[0].width_pct == pytest.approx(0.8), "0 总时长下应使用最小宽度"


def test_waterfall_slow_excludes_root_and_slowest_non_root() -> None:
    """慢判定与最慢点均排除根；阈值边界 duration == slow_ms 算慢。"""
    waterfall = build_waterfall(_qa_spans(), 150)
    bars = {bar.span.name: bar for bar in waterfall.bars}
    assert not bars["http.request"].is_slow, "根 span 不应标记为慢"
    assert bars["qa.ask"].is_slow, "200ms >= 150ms 应标记为慢"
    assert not bars["qa.retrieve"].is_slow
    assert waterfall.slow_count == 1
    assert waterfall.slowest_span is not None
    assert waterfall.slowest_span.name == "qa.ask", "最慢点应排除根并取非根最大耗时"
    assert [bar.span.name for bar in waterfall.bars if bar.is_slowest] == ["qa.ask"]

    edge = build_waterfall(
        [
            _span("root", "http.request", 0, 10),
            _span("child", "qa.ask", 0, 50, parent_id="root"),
        ],
        50,
    )
    assert {bar.span.name: bar for bar in edge.bars}["qa.ask"].is_slow, (
        "duration 等于 slow_ms 时应判慢"
    )

    root_only = build_waterfall([_span("root", "http.request", 0, 1000)], 100)
    assert root_only.slow_count == 0, "仅有根时不应有慢点"
    assert root_only.slowest_span is None, "仅有根时最慢点应为 None"


def test_waterfall_error_includes_root_and_missing_stages() -> None:
    """错误标记含根；缺失点位按问答链顺序区分必选/可选。"""
    spans = _qa_spans()
    spans[0]["status"] = "error"
    waterfall = build_waterfall(spans, 300)
    bars = {bar.span.name: bar for bar in waterfall.bars}
    assert bars["http.request"].is_error, "根 span 错误也应标记"
    assert bars["qa.retrieve"].is_error
    assert waterfall.error_count == 2, "错误数应包含根与非根 span"
    assert waterfall.kind == "qa"
    assert waterfall.required_missing == (
        "qa.authorize",
        "retrieval.bm25",
        "qa.rerank",
        "qa.generate",
        "generation.refusal_check",
    ), "必选缺失应按链路顺序返回，provider.chat 不应计入必选"
    assert waterfall.optional_missing == (
        "qa.history",
        "retrieval.vector",
        "provider.embedding",
        "retrieval.fusion",
        "provider.rerank",
        "generation.llm",
        "provider.chat",
        "generation.refusal_check_answer",
        "generation.citations",
        "qa.persist_session",
        "audit.record",
    ), "可选缺失应按链路顺序返回"


def test_waterfall_empty_input() -> None:
    """空输入返回空瀑布与空缺失列表。"""
    waterfall = build_waterfall(None, 300)
    assert waterfall.kind == "other"
    assert waterfall.bars == ()
    assert waterfall.total_ms == 0.0
    assert waterfall.slowest_span is None
    assert waterfall.error_count == 0
    assert waterfall.slow_count == 0
    assert waterfall.required_missing == ()
    assert waterfall.optional_missing == ()


# ---------------------------------------------------------------------------
# classify_route
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("route", "method", "kind", "title"),
    [
        ("/api/v1/qa/ask", "POST", "qa", "问答请求"),
        ("/api/v1/qa/stream", "POST", "qa", "问答请求"),
        ("/api/v1/qa/sessions/sess-1/messages", "POST", "qa", "问答请求"),
        ("/api/v1/documents", "POST", "ingest", "文档接入"),
        ("/api/v1/documents/async", "POST", "ingest", "文档接入"),
        ("/api/v1/index/rebuild", "POST", "rebuild", "索引重建"),
        ("/api/v1/documents/doc-1", "DELETE", "delete", "文档删除"),
        ("/api/v1/documents", "DELETE", "delete", "文档删除"),
        ("/api/v1/documents", "GET", "query", "查询请求"),
        ("/api/v1/audit/events", "GET", "query", "查询请求"),
        ("/api/v1/monitor/traces", "GET", "other", "其他请求"),
        ("/healthz", "GET", "other", "其他请求"),
        ("/api/v1/healthz", "GET", "other", "其他请求"),
        ("/api/v1/qa/ask", "PUT", "other", "其他请求"),
    ],
)
def test_classify_route_categories(route: str, method: str, kind: str, title: str) -> None:
    """五类路由及 monitor/health/非目标方法回退。"""
    assert classify_route(route, method) == (kind, title)


@pytest.mark.parametrize(
    ("route", "method", "kind"),
    [
        ("/api/v1/qa/ask/", "post", "qa"),
        ("/api/v1/qa/sessions/sess-1/messages/", "Post", "qa"),
        ("/api/v1/documents/", "POST", "ingest"),
        ("/api/v1/index/rebuild/", "post", "rebuild"),
        ("/api/v1/documents/doc-1/", "delete", "delete"),
    ],
)
def test_classify_route_normalizes_case_and_trailing_slash(
    route: str, method: str, kind: str
) -> None:
    """method 大小写与路由尾斜杠应归一后再分类。"""
    assert classify_route(route, method)[0] == kind


# ---------------------------------------------------------------------------
# trace_rows
# ---------------------------------------------------------------------------


def test_trace_rows_marks_4xx_as_client_error() -> None:
    """401/403/404/429 等 4xx 不得显示为「正常」。"""
    rows = trace_rows(
        [
            {
                "trace_id": "t-403",
                "started_at": "2026-11-13T01:02:03.000Z",
                "duration_ms": 5,
                "status": "ok",
                "slow": False,
                "span_count": 1,
                "attributes": {
                    "route": "/api/v1/documents",
                    "method": "GET",
                    "status_code": 403,
                },
            }
        ]
    )
    assert rows[0].status_label == "客户端错误"


def test_trace_rows_status_priority_and_route_fallback() -> None:
    """状态标签按 失败 > 慢 > 正常；route 缺失时回退 path，再回退占位符。"""
    rows = trace_rows(
        [
            {
                "trace_id": "t-error",
                "started_at": "2026-11-13T01:02:03.000Z",
                "duration_ms": 2000,
                "status": "error",
                "slow": True,
                "span_count": 5,
                "attributes": {"route": "/api/v1/qa/ask", "method": "post"},
            },
            {
                "trace_id": "t-slow",
                "started_at": "2026-11-13T01:02:03.000Z",
                "duration_ms": 1500,
                "status": "ok",
                "slow": True,
                "span_count": 4,
                "attributes": {"route": "/api/v1/documents", "method": "POST"},
            },
            {
                "trace_id": "t-ok",
                "started_at": "2026-11-13T01:02:03.000Z",
                "duration_ms": 20,
                "status": "ok",
                "slow": False,
                "span_count": 3,
                "attributes": {"route": "/api/v1/audit/events", "method": "GET"},
            },
            {
                "trace_id": "t-path",
                "started_at": "2026-11-13T01:02:03.000Z",
                "duration_ms": 10,
                "span_count": 1,
                "attributes": {"path": "/api/v1/documents/doc-1", "method": "delete"},
            },
            {"trace_id": "t-unknown", "started_at": "", "duration_ms": 5},
        ]
    )
    assert [row.status_label for row in rows] == ["失败", "慢", "正常", "正常", "正常"], (
        "状态标签优先级错误"
    )
    assert (rows[0].kind, rows[0].title) == ("qa", "问答请求")
    assert rows[0].method == "POST", "method 应统一大写"
    assert rows[1].kind == "ingest"
    assert rows[2].kind == "query"
    assert rows[3].route == "/api/v1/documents/doc-1", "route 缺失时应回退 attributes.path"
    assert rows[3].kind == "delete"
    assert rows[4].route == "—", "route/path 均缺失时应使用占位符"
    assert rows[4].kind == "other"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", rows[0].started_local), (
        "合法 ISO 时间应转换为本地时间格式"
    )


def test_trace_rows_time_fallback_and_empty_input() -> None:
    """时间解析失败保留原串；坏数值兜底；空输入返回空列表。"""
    rows = trace_rows(
        [{"trace_id": "t-bad", "started_at": "not-a-date", "duration_ms": "abc", "span_count": "2"}]
    )
    assert rows[0].started_local == "not-a-date", "无法解析的时间应原样返回"
    assert rows[0].duration_ms == 0.0
    assert rows[0].span_count == 2
    assert trace_rows([{"trace_id": "t1", "duration_ms": 1}])[0].started_local == ""
    assert trace_rows(None) == []
    assert trace_rows([]) == []


# ---------------------------------------------------------------------------
# missing_stages
# ---------------------------------------------------------------------------


def test_missing_stages_embedding_and_rerank_disabled() -> None:
    """embedding/rerank 关闭时相关点位应落入可选缺失，必选缺失为空。"""
    seen = {
        "http.request",
        "qa.ask",
        "qa.history",
        "qa.authorize",
        "qa.retrieve",
        "retrieval.bm25",
        "qa.rerank",
        "qa.generate",
        "generation.refusal_check",
        "provider.chat",
        "generation.refusal_check_answer",
        "generation.citations",
        "qa.persist_session",
        "audit.record",
    }
    required, optional = missing_stages("qa", seen)
    assert required == (), "关闭可选能力后不应出现必选缺失"
    assert optional == (
        "retrieval.vector",
        "provider.embedding",
        "retrieval.fusion",
        "provider.rerank",
        "generation.llm",
    ), "可选缺失应按链路顺序返回"


def test_missing_stages_index_rebuild_ingest_vs_rebuild() -> None:
    """index.rebuild 在 ingest 下可选、在 rebuild 下必选。"""
    seen = {"http.request", "ingest.load", "ingest.chunk", "ingest.index", "audit.record"}
    assert missing_stages("ingest", seen) == ((), ("index.rebuild",))
    assert missing_stages("rebuild", seen) == (("index.rebuild",), ())

    seen_with_rebuild = seen | {"index.rebuild"}
    assert missing_stages("ingest", seen_with_rebuild) == ((), ())
    assert missing_stages("rebuild", seen_with_rebuild) == ((), ())

    required, optional = missing_stages("rebuild", {"http.request", "audit.record"})
    assert required == ("ingest.load", "ingest.chunk", "ingest.index", "index.rebuild"), (
        "重建链路缺失应按链路顺序返回"
    )
    assert optional == ()


def test_missing_stages_unknown_kind() -> None:
    """未知 kind 不产生缺失项。"""
    assert missing_stages("weird", {"qa.ask"}) == ((), ())
    assert missing_stages("", ()) == ((), ())
    assert missing_stages(None, None) == ((), ())  # type: ignore[arg-type]


def test_provider_chat_is_optional_in_qa_chain() -> None:
    """拒答链路不调用 LLM：provider.chat 应为可选，缺失时不得计入必选缺失。"""
    meta = STAGE_META["provider.chat"]
    assert meta in QA_CHAIN, "provider.chat 应登记在问答链路中"
    assert meta.optional is True, "provider.chat 必须标记为可选点位"

    required, optional = missing_stages("qa", {"http.request", "qa.ask"})
    assert "provider.chat" not in required, "provider.chat 缺失不应报必选缺失"
    assert "provider.chat" in optional, "provider.chat 缺失应落入可选缺失"

    seen = {
        "http.request",
        "qa.ask",
        "qa.authorize",
        "qa.retrieve",
        "retrieval.bm25",
        "qa.rerank",
        "qa.generate",
        "generation.refusal_check",
    }
    required, optional = missing_stages("qa", seen)
    assert required == (), "核心必选点位齐全且 LLM 未触发时不应有必选缺失"
    assert optional == (
        "qa.history",
        "retrieval.vector",
        "provider.embedding",
        "retrieval.fusion",
        "provider.rerank",
        "generation.llm",
        "provider.chat",
        "generation.refusal_check_answer",
        "generation.citations",
        "qa.persist_session",
        "audit.record",
    ), "provider.chat 应按链路顺序出现在可选缺失中"


# ---------------------------------------------------------------------------
# extract_stage_metrics
# ---------------------------------------------------------------------------


def test_extract_stage_metrics_join_order_and_missing_quantiles() -> None:
    """histogram 按 span 联接 counter 错误数；已知 span 按链序、未知 span 追加在后。"""
    snapshot = _metric_snapshot()
    metrics = extract_stage_metrics(snapshot)
    assert [item.span for item in metrics] == [
        "qa.ask",
        "qa.authorize",
        "aaa.custom",
        "zzz.custom",
    ], "已知 span 应按链路顺序，未知 span 应后置并按名称排序"
    assert [item.chain_index for item in metrics] == sorted(
        item.chain_index for item in metrics
    ), "chain_index 应单调递增"

    ask = metrics[0]
    assert (ask.label, ask.layer) == ("问答编排", "编排层")
    assert (ask.count, ask.error_count) == (10, 2), "错误数应只统计 status=error 的 counter"
    assert (ask.p50_ms, ask.p95_ms, ask.p99_ms) == (5.5, 20.0, 50.0)
    assert ask.optional is False

    authorize = metrics[1]
    assert (authorize.label, authorize.layer) == ("权限校验", "安全治理层")
    assert (authorize.count, authorize.error_count) == (3, 0)
    assert (authorize.p50_ms, authorize.p95_ms, authorize.p99_ms) == (1.0, 0.0, 0.0), (
        "缺失分位数应按 0 兜底"
    )

    unknown = metrics[2]
    assert (unknown.label, unknown.layer) == ("aaa.custom", "未登记")
    assert unknown.chain_index > authorize.chain_index, "未知 span 应排在所有已知 span 之后"
    assert metrics[3].chain_index == unknown.chain_index + 1

    assert extract_stage_metrics({"metrics": snapshot}) == metrics, (
        "内层 metrics 快照应产出相同结果"
    )


def test_extract_stage_metrics_empty_and_bad_entries() -> None:
    """None、空快照、坏条目均安全返回空列表。"""
    assert extract_stage_metrics(None) == []
    assert extract_stage_metrics({}) == []
    assert extract_stage_metrics({"metrics": None}) == []
    assert extract_stage_metrics({"metrics": "bad"}) == []
    assert extract_stage_metrics({"gauges": []}) == []

    bad_snapshot = {
        "histograms": [
            None,
            3,
            "x",
            {"name": "finrag_span_duration_seconds", "labels": "bad"},
            {"name": "finrag_span_duration_seconds", "labels": {"span": ""}},
            {"name": "finrag_span_duration_seconds", "labels": {"span": 123}},
        ],
        "counters": [
            None,
            3,
            {"name": "finrag_span_total", "labels": []},
            {"name": "finrag_span_total", "labels": {"span": "qa.ask", "status": "ok"}, "value": 5},
            {"name": "finrag_span_total", "labels": {"span": ""}, "value": 1},
        ],
    }
    assert extract_stage_metrics(bad_snapshot) == [], "坏条目不应产生任何点位"


# ---------------------------------------------------------------------------
# HTML 构建
# ---------------------------------------------------------------------------


def test_monitor_css_colors_and_selector_scope() -> None:
    """CSS 应包含 8 个主题色（含主文字色 #D7DEEA），且选择器限定在 .fsm- 前缀下。"""
    css = monitor_css()
    for color in (
        "#0B1220",
        "#111A2B",
        "#E3B353",
        "#F4D68C",
        "#8FB7D9",
        "#93A0B8",
        "#E57373",
        "#D7DEEA",
    ):
        assert color in css, f"monitor_css 缺少主题色 {color}"
    assert css.lstrip().startswith("<style>") and css.rstrip().endswith("</style>")

    body = css[css.index("<style>") + len("<style>") : css.rindex("</style>")]
    selectors: list[str] = []
    for block in re.findall(r"([^{}]+)\{", body):
        selectors.extend(part.strip() for part in block.split(",") if part.strip())
    assert selectors, "monitor_css 未解析出任何选择器"
    for selector in selectors:
        assert selector.startswith(".fsm-"), f"选择器未限定在 .fsm- 前缀：{selector}"


def _flow_node_count(flow: tuple[FlowStep, ...]) -> int:
    return sum(len(branch) for step in flow for branch in step.branches)


def test_flow_charts_cover_every_chain_stage_once() -> None:
    """两条流程图必须逐一覆盖链路定义中的点位，不重不漏。"""
    for kind, chain in (("qa", QA_CHAIN), ("ingest", INGEST_CHAIN)):
        flow = FLOW_BY_KIND[kind]
        names = [name for step in flow for branch in step.branches for name in branch]
        assert sorted(names) == sorted(meta.name for meta in chain), (
            f"{kind} 流程图点位与链路定义不一致"
        )
        assert len(names) == len(set(names)), f"{kind} 流程图存在重复点位"
        assert all(name in STAGE_META for name in names), (
            f"{kind} 流程图引用了未登记元数据的点位"
        )
    assert FLOW_BY_KIND["rebuild"] is INGEST_FLOW, "重建请求应复用接入流程图"
    assert _flow_node_count(QA_FLOW) == len(QA_CHAIN)
    assert _flow_node_count(INGEST_FLOW) == len(INGEST_CHAIN)


def test_chain_flow_html_status_classes_and_text() -> None:
    """流程图自上而下渲染节点与箭头，并叠加状态；未知状态回退 idle。"""
    statuses = {
        "qa.ask": "slow",
        "qa.authorize": "error",
        "qa.retrieve": "missing",
        "retrieval.vector": "optional",
        "retrieval.fusion": "bogus",
    }
    out = chain_flow_html(QA_FLOW, statuses)
    assert out.startswith('<div class="fsm-flow">')
    assert out.count('class="fsm-flow-node ') == _flow_node_count(QA_FLOW), (
        "每个点位应渲染为一个流程节点"
    )
    assert out.count('class="fsm-flow-step fsm-flow-step--arrow"') == len(QA_FLOW) - 1, (
        "步骤之间应有向下箭头"
    )
    branch_count = sum(len(step.branches) for step in QA_FLOW)
    assert out.count("fsm-flow-arrow-right") == _flow_node_count(QA_FLOW) - branch_count, (
        "顺序分支内的节点应以右箭头连接"
    )
    assert out.count('class="fsm-flow-branches"') == 1, "并行召回应渲染为分支组"
    assert out.count('class="fsm-flow-branch"') == 2, "并行召回应包含两条分支"
    for span, status in (
        ("qa.ask", "slow"),
        ("qa.authorize", "error"),
        ("qa.retrieve", "missing"),
        ("retrieval.vector", "optional"),
    ):
        assert f'data-span="{span}" data-status="{status}"' in out, (
            f"{span} 未输出预期状态 {status}"
        )
        assert f"fsm-flow-node--{status}" in out, f"缺少状态样式类 fsm-flow-node--{status}"
    assert 'data-span="retrieval.fusion" data-status="idle"' in out, "未知状态应回退 idle"
    assert "未触发" in out and "未触发（可选）" in out, "缺失/可选点位应显示中文文案"
    assert "问答编排" in out and "混合检索" in out, "节点应显示中文点位名"
    assert "分支" in out and "可选" in out, "步骤备注应渲染在左侧标签下"


def test_chain_flow_html_escapes_dynamic_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """标签/层/作用与状态中的脚本和引号必须被转义。"""
    hostile = StageMeta(
        name='<script>alert("x")</script>',
        label='<script>alert(1)</script>',
        layer="<b>层</b>",
        purpose='引用 "quoted" & <img src=x>',
    )
    monkeypatch.setitem(STAGE_META, hostile.name, hostile)
    out = chain_flow_html((FlowStep("入口", ((hostile.name,),)),), {hostile.name: "slow"})
    assert "<script>" not in out, "动态 <script> 未被转义"
    assert "&lt;script&gt;" in out
    assert "<img" not in out and "&lt;img" in out
    assert "&quot;" in out, "动态引号未被转义"
    assert "&amp;" in out, "动态 & 未被转义"
    assert "&#10;" in out, "tooltip 换行应使用 &#10; 实体"


_INGEST_FLOW_MARKER = '<div class="fsm-chain-group">接入 / 索引链路</div>'


def _split_chain_flows(out: str) -> tuple[str, str]:
    """按第二个分组标题把组合流程图拆成问答链路 / 接入链路两段。"""
    assert _INGEST_FLOW_MARKER in out, "组合流程图缺少接入链路分组标题"
    qa_part, ingest_part = out.split(_INGEST_FLOW_MARKER, 1)
    assert '<div class="fsm-chain-group">问答链路</div>' in qa_part
    return qa_part, ingest_part


def test_chain_flows_html_kind_isolation() -> None:
    """仅 kind 匹配的流程图叠加状态，另一张保持 idle；rebuild 视为接入链路。"""
    statuses = {"qa.ask": "slow", "ingest.load": "error"}

    qa_out = chain_flows_html(statuses, kind="qa")
    qa_part, ingest_part = _split_chain_flows(qa_out)
    assert 'data-span="qa.ask" data-status="slow"' in qa_part, "kind=qa 时应叠加问答链路状态"
    assert "fsm-flow-node--slow" in qa_part
    assert 'data-span="ingest.load" data-status="idle"' in ingest_part, (
        "kind=qa 时接入链路应保持 idle"
    )
    assert "fsm-flow-node--error" not in ingest_part, "不匹配链路不应继承选中状态"

    ingest_out = chain_flows_html(statuses, kind="ingest")
    qa_part, ingest_part = _split_chain_flows(ingest_out)
    assert 'data-span="ingest.load" data-status="error"' in ingest_part, (
        "kind=ingest 时应叠加接入链路状态"
    )
    assert "fsm-flow-node--error" in ingest_part
    assert 'data-span="qa.ask" data-status="idle"' in qa_part, (
        "kind=ingest 时问答链路应保持 idle"
    )
    assert "fsm-flow-node--slow" not in qa_part

    rebuild_out = chain_flows_html({"index.rebuild": "error"}, kind="rebuild")
    qa_part, ingest_part = _split_chain_flows(rebuild_out)
    assert 'data-span="index.rebuild" data-status="error"' in ingest_part, (
        "kind=rebuild 应复用接入链路并叠加状态"
    )
    assert 'data-span="qa.ask" data-status="idle"' in qa_part


def test_chain_flows_html_default_and_unknown_kind_stay_idle() -> None:
    """默认调用与未知/空 kind 应兼容：两张流程图全部 idle 且不报错。"""
    total_stages = len(QA_CHAIN) + len(INGEST_CHAIN)
    for out in (
        chain_flows_html({"qa.ask": "slow", "ingest.load": "error"}),
        chain_flows_html({"qa.ask": "slow"}, kind=""),
        chain_flows_html({"qa.ask": "slow"}, kind="weird"),
        chain_flows_html(),
    ):
        _split_chain_flows(out)
        assert out.count('class="fsm-flow-node ') == total_stages, "组合流程图节点数不符"
        assert out.count('data-status="idle"') == total_stages, (
            "无匹配 kind 时所有节点应保持 idle"
        )
        assert "fsm-flow-node--slow" not in out and "fsm-flow-node--error" not in out, (
            "无匹配 kind 时不应叠加任何选中状态"
        )

    upper = chain_flows_html({"qa.ask": "slow"}, kind=" QA ")
    qa_part, _ = _split_chain_flows(upper)
    assert 'data-span="qa.ask" data-status="slow"' in qa_part, "kind 应归一化大小写与空白"


def test_waterfall_html_layout_and_badges() -> None:
    """瀑布输出概要、缩进、左侧偏移/宽度百分比与最慢/慢/错误徽标。"""
    waterfall = build_waterfall(_qa_spans(), 150)
    out = waterfall_html(waterfall)
    assert out.startswith('<div class="fsm-waterfall">')
    assert out.count('class="fsm-wf-row"') == len(waterfall.bars)
    for depth in (0, 1, 2):
        assert f'style="--fsm-depth:{depth}"' in out, f"缺少 depth={depth} 的缩进变量"
    assert "fsm-wf-bar--ok" in out and "fsm-wf-bar--slow" in out, "正常/慢条样式类缺失"
    assert "fsm-wf-bar--error" in out, "错误条样式类缺失"
    assert "fsm-wf-badge--slowest" in out, "最慢徽标缺失"
    assert "fsm-wf-badge--slow" in out, "慢徽标缺失"
    assert "fsm-wf-badge--error" in out, "错误徽标缺失"
    assert "总耗时" in out and "最慢点位" in out, "概要区缺失"
    assert "qa.ask" in out, "概要应显示最慢点位名"

    pairs = re.findall(r"left:([0-9.]+)%;width:([0-9.]+)%", out)
    assert len(pairs) == len(waterfall.bars), "每条 bar 应输出 left/width 百分比"
    for left, width in pairs:
        assert float(left) + float(width) <= 100.0 + 1e-6, (
            f"left={left}% + width={width}% 超过 100%"
        )


def test_waterfall_html_missing_sections_and_empty_state() -> None:
    """缺失区区分必选/可选；空瀑布输出灰色空态。"""
    root = _span(
        "root",
        "http.request",
        0,
        10,
        attributes={"route": "/api/v1/documents", "method": "POST"},
    )
    out = waterfall_html(build_waterfall([root], 100))
    assert 'class="fsm-wf-missing"' in out
    assert "必选缺失" in out and "ingest.load" in out
    assert "可选未触发" in out and "audit.record" in out and "（可选）" in out

    empty = waterfall_html(None)
    assert '<div class="fsm-waterfall">' in empty
    assert "无阶段数据" in empty
    assert waterfall_html(build_waterfall(None, 100)) == empty


def test_waterfall_html_escapes_dynamic_values() -> None:
    """span 名/错误/attributes 中的脚本与引号必须转义。"""
    hostile = _span(
        "root",
        '<script>alert("x")</script>',
        0,
        10,
        status="error",
        error='boom " & <script>',
        attributes={'"key"': '"><script>alert(1)</script>'},
    )
    out = waterfall_html(build_waterfall([hostile], 100))
    assert "<script>" not in out, "动态 <script> 未被转义"
    assert "&lt;script&gt;" in out
    assert '"><script>' not in out, "attributes 注入片段未被转义"
    assert "&quot;" in out, "动态引号未被转义"
    assert "&amp;" in out, "动态 & 未被转义"
    assert "&#10;" in out, "tooltip 换行应使用 &#10; 实体"


# ---------------------------------------------------------------------------
# 元数据完整性 / 依赖约束
# ---------------------------------------------------------------------------


def test_stage_metadata_integrity() -> None:
    """链路内 span 名唯一；中英文/作用非空；期望父节点均已登记。"""
    for chain in (QA_CHAIN, INGEST_CHAIN):
        names = [meta.name for meta in chain]
        assert len(names) == len(set(names)), f"链路内 span 名重复：{names}"
        assert isinstance(chain, tuple), "链路常量应为 tuple"

    assert CHAIN_BY_KIND == {"qa": QA_CHAIN, "ingest": INGEST_CHAIN, "rebuild": INGEST_CHAIN}
    assert set(STAGE_META) == {meta.name for meta in (*QA_CHAIN, *INGEST_CHAIN)}, (
        "STAGE_META 应覆盖两条链路的全部点位"
    )

    for name, meta in STAGE_META.items():
        assert meta.name == name, f"STAGE_META[{name}] 的名称不一致"
        assert meta.label.strip(), f"{name} 缺少中文名"
        assert meta.purpose.strip(), f"{name} 缺少作用说明"
        assert meta.layer.strip(), f"{name} 缺少所属层"
        for parent in meta.expected_parents:
            assert parent in STAGE_META, f"{name} 的期望父节点 {parent} 未登记"

    roots = [meta.name for meta in STAGE_META.values() if not meta.expected_parents]
    assert roots == ["http.request"], f"根节点应仅有 http.request，实际为 {roots}"


def test_monitor_view_source_has_no_streamlit_import() -> None:
    """monitor_view 必须是纯逻辑模块，不 import Streamlit。"""
    assert MONITOR_VIEW_SOURCE.is_file(), f"未找到实现文件：{MONITOR_VIEW_SOURCE}"
    source = MONITOR_VIEW_SOURCE.read_text(encoding="utf-8")
    assert "import streamlit" not in source, "monitor_view 不应依赖 streamlit"
    assert "from streamlit" not in source, "monitor_view 不应依赖 streamlit"
