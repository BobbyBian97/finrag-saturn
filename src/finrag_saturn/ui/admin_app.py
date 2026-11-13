"""管理端入口（Streamlit）：文档接入 / 语料管理 / 索引状态 / 审计检索，经 REST API。

启动：
    python -m streamlit run src/finrag_saturn/ui/admin_app.py
"""
from __future__ import annotations

from pathlib import Path

import streamlit as st

from finrag_saturn.config import Settings
from finrag_saturn.ui.api_client import api_error_message, api_request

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
    status, payload = api_request(
        settings, "GET", "/api/v1/monitor/status", user=user
    )
    if status != 200:
        st.error(api_error_message(payload))
        return
    if not payload.get("enabled"):
        st.info("链路监控未启用（FINRAG_MONITORING_ENABLE=false）。")
        return
    st.caption(
        f"环境 {payload.get('env')} · 采样率 {payload.get('sample_rate')} · "
        f"最近链路 {payload.get('trace_count')} · "
        f"Prometheus {payload.get('prometheus_path')}"
    )

    limit = st.slider(
        "最近链路条数", min_value=10, max_value=200, value=50, step=10
    )
    status, payload = api_request(
        settings,
        "GET",
        "/api/v1/monitor/traces",
        user=user,
        params={"limit": int(limit)},
    )
    if status != 200:
        st.error(api_error_message(payload))
        return
    traces = payload.get("traces", [])
    if not traces:
        st.info("暂无链路数据，先在问答端发起一次提问。")
    else:
        st.dataframe(traces, use_container_width=True)
        trace_id = st.selectbox(
            "查看链路详情", [item["trace_id"] for item in traces]
        )
        status, detail = api_request(
            settings,
            "GET",
            f"/api/v1/monitor/traces/{trace_id}",
            user=user,
        )
        if status == 200:
            st.markdown("**阶段瀑布**")
            st.dataframe(detail.get("spans", []), use_container_width=True)
        else:
            st.error(api_error_message(detail))

    status, snapshot = api_request(
        settings, "GET", "/api/v1/monitor/metrics", user=user
    )
    if status != 200:
        st.error(api_error_message(snapshot))
        return
    st.markdown("**指标快照**")
    metrics = snapshot.get("metrics", {})
    for title, key in (
        ("延迟分位（毫秒）", "histograms"),
        ("计数器", "counters"),
        ("仪表盘", "gauges"),
    ):
        rows = metrics.get(key, [])
        if rows:
            st.caption(title)
            st.dataframe(rows, use_container_width=True)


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
