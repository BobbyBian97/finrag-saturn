"""管理端入口（Streamlit）：文档接入 / 语料管理 / 索引状态 / 审计检索，经 REST API。

启动：
    python -m streamlit run src/finrag_saturn/ui/admin_app.py
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import streamlit as st

from finrag_saturn.config import Settings
from finrag_saturn.ui.api_client import api_error_message, api_request
from finrag_saturn.ui.monitor_view import (
    HELP_MARKDOWN,
    build_waterfall,
    chain_flows_html,
    extract_stage_metrics,
    glossary_rows,
    metric_chart_rows,
    metric_table_rows,
    monitor_css,
    stage_overlay,
    trace_rows,
    trace_table_rows,
    waterfall_html,
)

_SUPPORTED = ["pdf", "docx", "html", "htm", "xlsx", "csv", "txt", "md"]


def _ingest_page(settings: Settings, user: str) -> None:
    st.subheader("文档接入（F-01/F-02/F-03）")
    corpus_id = st.text_input("语料库 ID", value="research")
    title = st.text_input("标题（可选，默认取文件名）")
    data_level = st.selectbox("数据分级", ["internal", "public", "sensitive"])

    uploaded = st.file_uploader("上传文件", type=_SUPPORTED)
    server_path = st.text_input("或登记服务器本地路径（与 API 同机）")

    if st.button("接入文档", type="primary"):
        source = server_path.strip()
        file_format = None
        if uploaded is not None:
            upload_dir = Path(settings.data_dir) / "uploads"
            upload_dir.mkdir(parents=True, exist_ok=True)
            target = upload_dir / uploaded.name
            target.write_bytes(uploaded.getbuffer())
            source = str(target)
            file_format = Path(uploaded.name).suffix.lstrip(".").lower()
        if not source:
            st.warning("请上传文件或填写服务器路径")
            return

        status, payload = api_request(
            settings,
            "POST",
            "/api/v1/documents",
            user=user,
            json={
                "source_uri": source,
                "corpus_id": corpus_id,
                "title": title or None,
                "format": file_format,
                "data_level": data_level,
            },
        )
        if status == 200:
            st.success(f"接入成功：{payload['title']}（状态 {payload['parse_status']}）")
            st.json(payload)
        else:
            st.error(f"接入失败：{api_error_message(payload)}")


def _documents_page(settings: Settings, user: str) -> None:
    st.subheader("语料管理（F-09）")
    corpus_id = st.text_input("按语料库筛选（留空为全部）", value="")
    params = {"corpus_id": corpus_id} if corpus_id else None
    status, payload = api_request(
        settings, "GET", "/api/v1/documents", user=user, params=params
    )
    if status != 200:
        st.error(api_error_message(payload))
        return
    if not payload:
        st.info("暂无可见文档（需管理员接入或将用户加入授权矩阵）")
        return
    st.dataframe(payload, use_container_width=True)

    document_id = st.selectbox("选择文档", [item["id"] for item in payload])
    if st.button("删除文档"):
        status, result = api_request(
            settings, "DELETE", f"/api/v1/documents/{document_id}", user=user
        )
        if status == 200:
            st.success("已删除，刷新页面查看")
        else:
            st.error(api_error_message(result))

    if st.button("查看所选文档状态"):
        status, result = api_request(
            settings, "GET", f"/api/v1/documents/{document_id}/status", user=user
        )
        if status == 200:
            st.json(result)
        else:
            st.error(api_error_message(result))


def _index_page(settings: Settings, user: str) -> None:
    st.subheader("索引状态（F-03）")
    status, payload = api_request(settings, "GET", "/api/v1/index/stats", user=user)
    if status == 200 and payload:
        st.dataframe(payload, use_container_width=True)
    elif status == 200:
        st.info("索引尚未建立")
    else:
        st.error(api_error_message(payload))

    corpus_id = st.text_input("重建语料库（* 为全部）", value="*")
    if st.button("重建索引"):
        status, result = api_request(
            settings,
            "POST",
            "/api/v1/index/rebuild",
            user=user,
            json={"corpus_id": corpus_id or "*"},
        )
        if status == 200:
            st.success("重建完成")
            st.json(result)
        else:
            st.error(api_error_message(result))


def _audit_page(settings: Settings, user: str) -> None:
    st.subheader("审计检索（F-11）")
    filter_user = st.text_input("用户 ID（留空不限）")
    action = st.selectbox(
        "动作",
        [
            "",
            "QUERY",
            "ANSWER",
            "REFUSAL",
            "DOC_UPLOAD",
            "DOC_DELETE",
            "INDEX_REBUILD",
            "AUTH_DENY",
        ],
    )
    since = st.text_input("起始时间（ISO，如 2026-11-01）")
    limit = st.number_input("返回条数", min_value=1, max_value=1000, value=100)

    if st.button("查询"):
        params = {"limit": int(limit)}
        if filter_user:
            params["user_id"] = filter_user
        if action:
            params["action"] = action
        if since:
            params["since"] = since
        status, payload = api_request(
            settings, "GET", "/api/v1/audit/events", user=user, params=params
        )
        if status == 200:
            st.dataframe(payload, use_container_width=True)
        else:
            st.error(api_error_message(payload))


def _monitor_page(settings: Settings, user: str) -> None:
    st.subheader("链路监控（全链路追踪 / 指标）")
    status, payload = api_request(settings, "GET", "/api/v1/monitor/status", user=user)
    if status != 200:
        st.error(api_error_message(payload))
        return
    if not payload.get("enabled"):
        st.info("链路监控未启用（FINRAG_MONITORING_ENABLE=false）。")
        return
    slow_ms = int(payload.get("slow_ms") or 0)
    st.caption(
        f"环境 {payload.get('env')} · 采样率 {payload.get('sample_rate')} · 慢阈值 {slow_ms} ms · "
        f"缓存链路 {payload.get('trace_count')} 条 · Prometheus {payload.get('prometheus_path')}"
    )

    # 「最近链路」快照 + 手动刷新：仅在首次进入或点击刷新时请求，
    # 其余 rerun 复用快照，保证表格行号与 trace_id 的映射稳定。
    if "fsm_traces" not in st.session_state:
        status, payload = api_request(
            settings, "GET", "/api/v1/monitor/traces", user=user, params={"limit": 100}
        )
        if status != 200:
            st.error(api_error_message(payload))
            return
        st.session_state["fsm_traces"] = (
            payload.get("traces", []) if isinstance(payload, dict) else []
        )
    if "fsm_table_epoch" not in st.session_state:
        st.session_state["fsm_table_epoch"] = 0
    if "fsm_trace_failed" not in st.session_state:
        st.session_state["fsm_trace_failed"] = set()

    traces = st.session_state["fsm_traces"]
    rows = trace_rows(traces)
    row_ids = {row.trace_id for row in rows}
    selected = str(st.session_state.get("fsm_trace_id") or "")
    if selected and selected not in row_ids:
        selected = ""
        st.session_state.pop("fsm_trace_id", None)
    detail: dict[str, Any] = {}
    waterfall = None
    overlay: dict[str, str] = {}
    if selected:
        status, detail = api_request(
            settings, "GET", f"/api/v1/monitor/traces/{selected}", user=user
        )
        if status == 200:
            spans = detail.get("spans", [])
            waterfall = build_waterfall(spans, slow_ms, total_ms=detail.get("duration_ms"))
            overlay = stage_overlay(spans, slow_ms, waterfall)
        else:
            st.error(api_error_message(detail))
            st.session_state.pop("fsm_trace_id", None)
            # 记住取详情失败的链路，避免表格选择事件反复触发 rerun 死循环。
            st.session_state["fsm_trace_failed"].add(selected)
            detail = {}
    map_kind = waterfall.kind if waterfall is not None else ""
    st.markdown("#### 全链路流程图")
    st.html(monitor_css() + chain_flows_html(overlay, kind=map_kind))
    st.markdown("#### 最近链路")
    if st.button("刷新链路数据"):
        status, payload = api_request(
            settings, "GET", "/api/v1/monitor/traces", user=user, params={"limit": 100}
        )
        if status != 200:
            st.error(api_error_message(payload))
        else:
            fresh = payload.get("traces", []) if isinstance(payload, dict) else []
            st.session_state["fsm_traces"] = fresh
            st.session_state["fsm_table_epoch"] = (
                int(st.session_state["fsm_table_epoch"]) + 1
            )
            st.session_state["fsm_trace_failed"] = set()
            fresh_ids = {row.trace_id for row in trace_rows(fresh)}
            if st.session_state.get("fsm_trace_id") not in fresh_ids:
                st.session_state.pop("fsm_trace_id", None)
            st.rerun()
    if rows:
        epoch = st.session_state["fsm_table_epoch"]
        event = st.dataframe(
            trace_table_rows(rows), hide_index=True, use_container_width=True,
            on_select="rerun", selection_mode="single-row",
            key=f"fsm_trace_table_{epoch}",
        )
        picked = getattr(getattr(event, "selection", None), "rows", None) or []
        picked_id = ""
        if picked and 0 <= int(picked[0]) < len(rows):
            picked_id = rows[int(picked[0])].trace_id
        if (
            picked_id
            and picked_id not in st.session_state["fsm_trace_failed"]
            and picked_id != st.session_state.get("fsm_trace_id", "")
        ):
            st.session_state["fsm_trace_id"] = picked_id
            st.rerun()
    else:
        st.info("暂无链路数据，先在问答端发起一次提问。")
    st.markdown("#### 单链路阶段瀑布")
    if waterfall is None:
        st.caption("在上方表格选择一条链路，查看阶段瀑布与缺失点位。")
    else:
        st.html(waterfall_html(waterfall))
    status, snapshot = api_request(settings, "GET", "/api/v1/monitor/metrics", user=user)
    if status != 200:
        st.error(api_error_message(snapshot))
        return
    metrics = extract_stage_metrics(snapshot)
    st.markdown("#### 点位聚合耗时")
    if metrics:
        st.dataframe(metric_table_rows(metrics), hide_index=True, use_container_width=True)
        chart_rows = metric_chart_rows(metrics)
        # P95 横向柱状图按链路顺序排列而非按数值排序；Altair 不可用时退回原生 bar_chart。
        try:
            import altair as alt
            import pandas as pd

            labels = [row["点位"] for row in chart_rows]
            chart = (
                alt.Chart(pd.DataFrame(chart_rows))
                .mark_bar()
                .encode(
                    x=alt.X("P95（毫秒）:Q", title="P95（毫秒）"),
                    y=alt.Y("点位:N", sort=labels, title=None),
                    tooltip=["点位:N", "P95（毫秒）:Q"],
                )
            )
            st.altair_chart(chart, use_container_width=True)
        except Exception:
            if "horizontal" in inspect.signature(st.bar_chart).parameters:
                st.bar_chart(chart_rows, x="P95（毫秒）", y="点位", horizontal=True)
            else:
                st.bar_chart(chart_rows, x="P95（毫秒）", y="点位")
    else:
        st.info("暂无点位耗时指标，先发起一次请求。")
    st.markdown(HELP_MARKDOWN)
    st.markdown("#### 点位术语表")
    st.dataframe(glossary_rows(), hide_index=True, use_container_width=True)
    raw_items = [("原始数据：链路列表", traces), ("原始数据：指标快照", snapshot)]
    if detail:
        raw_items.insert(1, ("原始数据：spans", detail.get("spans", [])))
    for title, raw in raw_items:
        with st.expander(title):
            st.json(raw)


def main() -> None:
    st.set_page_config(page_title="FinRAG-Saturn 管理端", page_icon="🪐", layout="wide")
    settings = Settings.from_env()

    st.title("FinRAG-Saturn · 管理端")
    user = st.sidebar.text_input("操作人", value="admin")
    page = st.sidebar.selectbox(
        "功能",
        ["文档接入", "语料管理", "索引状态", "审计检索", "链路监控", "评测看板"],
    )
    st.sidebar.caption(f"API：{settings.api_base_url}")

    if page == "文档接入":
        _ingest_page(settings, user)
    elif page == "语料管理":
        _documents_page(settings, user)
    elif page == "索引状态":
        _index_page(settings, user)
    elif page == "审计检索":
        _audit_page(settings, user)
    elif page == "链路监控":
        _monitor_page(settings, user)
    else:
        st.subheader("评测看板（F-12）")
        st.info("评测工作台为二期功能（FRS-RA-003 第 13 章）。")


main()
