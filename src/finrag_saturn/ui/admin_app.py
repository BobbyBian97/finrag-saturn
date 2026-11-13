"""管理端入口（Streamlit）：文档接入 / 语料管理 / 索引状态 / 评测看板 / 审计检索。

管理端是问答端的支撑轨道：每个页面都说明「对问答端的影响」，
关键操作给出下一步与问答端结果。全部数据仍经 REST API 获取。

启动：
    python -m streamlit run src/finrag_saturn/ui/admin_app.py
"""
from __future__ import annotations

import html
import inspect
from pathlib import Path
from typing import Any

import streamlit as st

from finrag_saturn.config import Settings
from finrag_saturn.ui import theme
from finrag_saturn.ui.api_client import api_error_message, api_request
from finrag_saturn.ui.components import admin_ui, brand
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
_DATA_LEVELS = ("internal", "public", "sensitive")
_ACTION_OPTIONS = [
    "",
    "QUERY",
    "ANSWER",
    "REFUSAL",
    "DOC_UPLOAD",
    "DOC_DELETE",
    "INDEX_REBUILD",
    "AUTH_DENY",
]

_NAV_GROUPS: tuple[tuple[str, str, tuple[tuple[str, str, str], ...]], ...] = (
    (
        "供给",
        "让知识进入系统",
        (
            ("ingest", "文档接入", ":material/upload:"),
            ("documents", "语料管理", ":material/folder:"),
        ),
    ),
    ("就绪", "让知识可被检索", (("index", "索引状态", ":material/layers:"),)),
    ("质量", "证明问答可信", (("eval", "评测看板", ":material/query_stats:"),)),
    ("反馈", "回看真实问答", (("audit", "审计检索", ":material/manage_search:"),)),
    ("观测", "看清问答链路的每一步", (("monitor", "链路监控", ":material/monitoring:"),)),
)
_PAGE_KEYS = {item[0] for _, _, items in _NAV_GROUPS for item in items}
_DEFAULT_PAGE = "ingest"

_LEVEL_OPTION_LABELS = {
    "internal": "内部 · internal",
    "public": "公开 · public",
    "sensitive": "敏感 · sensitive",
}


# ---------------------------------------------------------------------------
# 状态与通用工具
# ---------------------------------------------------------------------------
def _init_state() -> None:
    st.session_state.setdefault("admin_page", _DEFAULT_PAGE)
    st.session_state.setdefault("admin_user", "admin")
    st.session_state.setdefault("admin_ingest_result", None)
    st.session_state.setdefault("admin_rebuild_result", None)
    st.session_state.setdefault("admin_doc_status", None)
    st.session_state.setdefault("admin_audit_result", None)


def _set_page(page: str) -> None:
    st.session_state.admin_page = page


def _set_flash(title: str, body: str, *, tag: str = "已完成") -> None:
    st.session_state["admin_flash"] = {"title": title, "body": body, "tag": tag}


def _render_flash() -> None:
    flash = st.session_state.pop("admin_flash", None)
    if isinstance(flash, dict):
        admin_ui.render_success(
            title=str(flash.get("title") or "操作完成"),
            body=str(flash.get("body") or ""),
            tag=str(flash.get("tag") or "已完成"),
        )


def _clear_health_cache() -> None:
    _fetch_health_snapshot.clear()


def _count(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _aggregate_stats(stats: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """优先使用「全部语料（*）」统计，避免与分语料行重复计数。"""
    if not stats:
        return None
    star = next((row for row in stats if str(row.get("corpus_id")) == "*"), None)
    if star is not None:
        return star
    phases = {str(row.get("phase") or "idle") for row in stats}
    phase = "indexed" if phases == {"indexed"} else ("partial" if phases - {"idle"} else "idle")
    updated = [str(row.get("updated_at")) for row in stats if row.get("updated_at")]
    return {
        "corpus_id": "*",
        "doc_count": sum(_count(row.get("doc_count")) for row in stats),
        "chunk_count": sum(_count(row.get("chunk_count")) for row in stats),
        "phase": phase,
        "updated_at": max(updated) if updated else None,
    }


def _phase_label(phase: Any) -> str:
    return {"indexed": "已就绪", "idle": "未建立", "partial": "部分就绪"}.get(
        str(phase or ""), str(phase or "未知")
    )


def _doc_status_options(documents: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"indexed": 0, "unready": 0, "failed": 0}
    for doc in documents:
        status = str(doc.get("parse_status") or "")
        if status == "indexed":
            counts["indexed"] += 1
        elif status == "failed":
            counts["failed"] += 1
            counts["unready"] += 1
        else:
            counts["unready"] += 1
    return counts


def _doc_option_label(documents: list[dict[str, Any]]) -> Any:
    lookup = {str(doc.get("id")): doc for doc in documents}

    def _format(document_id: str) -> str:
        doc = lookup.get(str(document_id), {})
        title = str(doc.get("title") or "未命名文档")
        return f"{title} · {doc.get('corpus_id', '—')} · {str(document_id)[:8]}"

    return _format


# ---------------------------------------------------------------------------
# 侧栏：紧凑品牌 + 分组导航 + 问答端健康
# ---------------------------------------------------------------------------
@st.cache_data(ttl=120, show_spinner=False)
def _fetch_health_snapshot(
    api_base_url: str, timeout: float, user: str
) -> dict[str, Any]:
    """问答端健康摘要：只取现有 API，失败时保留状态码供界面标注占位。"""
    settings = Settings(api_base_url=api_base_url, timeout=timeout)
    doc_status, documents = api_request(
        settings, "GET", "/api/v1/documents", user=user
    )
    index_status, stats = api_request(
        settings, "GET", "/api/v1/index/stats", user=user
    )
    return {
        "documents": {
            "status": doc_status,
            "payload": documents if isinstance(documents, list) else None,
        },
        "index": {
            "status": index_status,
            "payload": stats if isinstance(stats, list) else None,
        },
    }


def _render_health(settings: Settings, user: str) -> None:
    snapshot = _fetch_health_snapshot(settings.api_base_url, settings.timeout, user)
    doc_info = snapshot.get("documents") or {}
    index_info = snapshot.get("index") or {}

    documents = doc_info.get("payload") if doc_info.get("status") == 200 else None
    stats = index_info.get("payload") if index_info.get("status") == 200 else None

    rows: list[dict[str, str]] = []
    if isinstance(documents, list):
        corpora = {str(doc.get("corpus_id") or "") for doc in documents}
        rows.append(
            {
                "label": "语料 / 文档",
                "value": f"{len(corpora)} / {len(documents)}",
                "tone": "ok" if documents else "warn",
                "hint": "当前账号可见范围",
            }
        )
    else:
        rows.append(
            {
                "label": "语料 / 文档",
                "value": "读取失败",
                "tone": "bad",
                "hint": "文档 API 不可达或无权限",
            }
        )

    if isinstance(stats, list):
        aggregate = _aggregate_stats(stats)
        chunks = _count(aggregate.get("chunk_count")) if aggregate else 0
        if not aggregate or chunks == 0:
            rows.append(
                {
                    "label": "索引",
                    "value": "未建立",
                    "tone": "warn",
                    "hint": "问答端暂无可检索内容",
                }
            )
        else:
            indexed = (
                sum(1 for doc in documents if doc.get("parse_status") == "indexed")
                if isinstance(documents, list)
                else None
            )
            total = len(documents) if isinstance(documents, list) else None
            if total is not None and indexed is not None and indexed < total:
                value, tone = "部分就绪", "warn"
                hint = f"{chunks:,} 块 · {total - indexed} 份文档未索引"
            else:
                value, tone = _phase_label(aggregate.get("phase")), "ok"
                hint = f"{chunks:,} 块"
                if total is not None and indexed is not None:
                    hint += f" · {indexed} 份文档已索引"
            rows.append({"label": "索引", "value": value, "tone": tone, "hint": hint})
    elif index_info.get("status") != 200:
        rows.append(
            {
                "label": "索引",
                "value": "读取失败",
                "tone": "bad",
                "hint": "索引 API 不可达或无权限",
            }
        )
    else:
        rows.append(
            {
                "label": "索引",
                "value": "占位",
                "tone": "",
                "hint": "索引 API 返回异常，暂不展示",
            }
        )

    # 拒答率依赖审计接口，而审计查询本身会写入 AUDIT_VIEW 留痕；
    # 为避免打开管理端就污染审计日志，这里不自动查询，引导到审计检索显式查看。
    rows.append(
        {
            "label": "近期拒答率",
            "value": "—",
            "tone": "",
            "hint": "到「审计检索」显式查询真实事件",
        }
    )

    admin_ui.render_health_summary(
        rows, note="缓存 2 分钟 · 基于文档与索引 API · 当前账号可见范围"
    )
    if st.button(
        "刷新健康摘要",
        icon=":material/refresh:",
        type="tertiary",
        width="stretch",
        key="fs-health-refresh",
    ):
        _clear_health_cache()
        st.rerun()


def _render_sidebar(settings: Settings) -> str:
    with st.sidebar:
        brand.render_compact_brand(subtitle="管理端 · 支撑轨道")
        st.text_input(
            "操作人",
            key="admin_user",
            help="作为 X-FinRAG-User 调用 API，并写入审计记录",
        )
        user = str(st.session_state.admin_user).strip() or "anonymous"

        current = st.session_state.admin_page
        active_styles: list[str] = []
        for group, hint, items in _NAV_GROUPS:
            st.markdown(
                f'<div class="fs-nav-group">{html.escape(group)}'
                f'<span class="fs-nav-group__hint">{html.escape(hint)}</span></div>',
                unsafe_allow_html=True,
            )
            for page_key, label, icon in items:
                with st.container(key=f"fs-nav-{page_key}"):
                    st.button(
                        label,
                        key=f"fs-nav-btn-{page_key}",
                        icon=icon,
                        width="stretch",
                        on_click=_set_page,
                        args=(page_key,),
                    )
                if page_key == current:
                    active_styles.append(
                        f".st-key-fs-nav-{page_key} button {{"
                        " border-color: rgba(227, 179, 83, 0.28);"
                        " background: var(--fs-gold-soft);"
                        " color: var(--fs-gold-bright);"
                        " box-shadow: inset 2px 0 0 var(--fs-gold);"
                        " }"
                    )
        if active_styles:
            st.markdown(
                f"<style>{''.join(active_styles)}</style>", unsafe_allow_html=True
            )

        st.divider()
        _render_health(settings, user)
        st.markdown(
            f'<div class="fs-side-foot">API · '
            f"<b>{html.escape(settings.api_base_url)}</b></div>",
            unsafe_allow_html=True,
        )
    return user


# ---------------------------------------------------------------------------
# 文档接入（供给）
# ---------------------------------------------------------------------------
def _render_ingest_result() -> None:
    result = st.session_state.get("admin_ingest_result")
    if not isinstance(result, dict):
        return
    title = str(result.get("title") or "未命名文档")
    corpus_id = str(result.get("corpus_id") or "—")
    source_uri = str(result.get("source_uri") or "—")
    status_label, _ = admin_ui.parse_status_label(result.get("parse_status"))
    admin_ui.render_success(
        title=f"已接入：{title}",
        tag=f"状态 · {status_label}",
        body=(
            f"语料库 {corpus_id} · 来源 {source_uri}。"
            "接入完成不等于问答端立即可见，请继续完成索引。"
        ),
    )
    admin_ui.render_flow(
        (
            ("接入完成", "文档已登记，解析状态已更新。"),
            ("下一步：重建索引", "到「索引状态」重建语料库索引，让切片进入检索层。"),
            ("问答端可引用", "索引完成后，问答端才能稳定检索并引用该文档。"),
        )
    )
    col_goto, col_close = st.columns(2)
    with col_goto:
        if st.button(
            "前往索引状态",
            icon=":material/east:",
            type="secondary",
            width="stretch",
            key="fs-ingest-goto-index",
        ):
            st.session_state.admin_page = "index"
            st.rerun()
    with col_close:
        if st.button(
            "关闭提示",
            type="tertiary",
            width="stretch",
            key="fs-ingest-dismiss",
        ):
            st.session_state.admin_ingest_result = None
            st.rerun()
    with st.expander("查看接入响应"):
        st.json(result)


def _ingest_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "供给 · SUPPLY / 01",
        "文档接入",
        "让知识进入系统：登记来源、归属语料并标注数据分级。",
    )
    admin_ui.render_impact(
        "文档接入只完成登记与解析；重建索引后，问答端才能稳定检索并引用该文档。"
        "尚未进入索引的内容不会出现在回答依据中。"
    )
    _render_ingest_result()

    with st.container(key="fs-panel-ingest"):
        nonce = st.session_state.setdefault("admin_ingest_form_nonce", 0)
        with st.form(f"fs_ingest_form_{nonce}", border=False):
            st.markdown(
                '<div class="fs-form-section"><b>01</b>文件与来源</div>',
                unsafe_allow_html=True,
            )
            uploaded = st.file_uploader(
                "上传文件",
                type=_SUPPORTED,
                key=f"fs-ingest-file-{nonce}",
                help="支持 PDF / DOCX / HTML / XLSX / CSV / TXT / MD",
            )
            server_path = st.text_input(
                "或登记服务器本地路径（与 API 同机）",
                key=f"fs-ingest-path-{nonce}",
                placeholder="D:/data/reports/2025-annual.pdf",
            )
            st.markdown(
                '<p class="fs-form-hint">上传文件优先于服务器路径；'
                "路径方式要求 API 服务进程可读。接入后请重建索引，问答端才会引用。</p>",
                unsafe_allow_html=True,
            )

            st.markdown(
                '<div class="fs-form-section"><b>02</b>语料库与标题</div>',
                unsafe_allow_html=True,
            )
            col_corpus, col_title = st.columns([1, 1.2])
            with col_corpus:
                corpus_id = st.text_input(
                    "语料库 ID",
                    value="research",
                    key=f"fs-ingest-corpus-{nonce}",
                    help="语料库与授权矩阵共同决定问答端的可见范围",
                )
            with col_title:
                title = st.text_input(
                    "标题（可选，默认取文件名）",
                    key=f"fs-ingest-title-{nonce}",
                    placeholder="例如：2025 年年度报告",
                )

            st.markdown(
                '<div class="fs-form-section"><b>03</b>数据分级</div>',
                unsafe_allow_html=True,
            )
            data_level = st.selectbox(
                "数据分级",
                _DATA_LEVELS,
                format_func=lambda value: _LEVEL_OPTION_LABELS.get(value, value),
                key=f"fs-ingest-level-{nonce}",
                help="分级决定哪些用户能在问答端检索到该文档",
            )
            st.markdown(
                '<p class="fs-form-hint">分级越敏感，问答端的可见范围越窄；'
                "请与语料授权矩阵保持一致。</p>",
                unsafe_allow_html=True,
            )

            submitted = st.form_submit_button(
                "接入文档", type="primary", width="stretch"
            )

        if submitted:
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
            else:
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
                    st.session_state.admin_ingest_result = payload
                    st.session_state.admin_ingest_form_nonce = nonce + 1
                    _clear_health_cache()
                    st.rerun()
                else:
                    st.error(f"接入失败：{api_error_message(payload)}")


# ---------------------------------------------------------------------------
# 语料管理（供给）
# ---------------------------------------------------------------------------
def _documents_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "供给 · SUPPLY / 02",
        "语料管理",
        "管理知识范围、语料归属与问答端的可见边界。",
    )
    admin_ui.render_impact(
        "这里的语料与分级决定问答端能检索到什么。删除文档会同步移除切片与索引，"
        "问答端将不再引用该文档。"
    )

    with st.container(key="fs-panel-doc-filter"):
        col_corpus, col_keyword = st.columns(2)
        with col_corpus:
            corpus_filter = st.text_input(
                "按语料库筛选（留空为全部）",
                key="fs-doc-corpus-filter",
                placeholder="例如：research",
            )
        with col_keyword:
            keyword = st.text_input(
                "按标题 / 来源筛选",
                key="fs-doc-keyword",
                placeholder="客户端筛选，便于定位",
            )

    params = {"corpus_id": corpus_filter} if corpus_filter else None
    status, payload = api_request(
        settings, "GET", "/api/v1/documents", user=user, params=params
    )
    if status != 200:
        st.error(api_error_message(payload))
        return
    documents = payload if isinstance(payload, list) else []
    if not documents:
        admin_ui.render_empty_card(
            "暂无可见文档",
            "当前账号在该筛选范围内没有可见文档。可在「文档接入」补充语料，"
            "或将用户加入对应语料库的授权矩阵。",
        )
        return

    counts = _doc_status_options(documents)
    corpora = {str(doc.get("corpus_id") or "") for doc in documents}
    admin_ui.render_stat_cards(
        (
            {
                "label": "可见文档",
                "value": str(len(documents)),
                "hint": f"{len(corpora)} 个语料库 · 当前账号可见",
                "tone": "ice",
            },
            {
                "label": "已索引",
                "value": str(counts["indexed"]),
                "hint": "可被问答端检索与引用",
            },
            {
                "label": "未就绪",
                "value": str(counts["unready"]),
                "hint": "待处理 / 解析中 / 索引中 / 失败",
                "tone": "ice" if counts["unready"] else "muted",
            },
            {
                "label": "解析失败",
                "value": str(counts["failed"]),
                "hint": "需检查来源文件与解析器",
                "tone": "danger" if counts["failed"] else "muted",
            },
        )
    )

    needle = keyword.strip().lower()
    filtered = [
        doc
        for doc in documents
        if not needle
        or needle
        in f"{doc.get('title') or ''} {doc.get('source_uri') or ''}".lower()
    ]
    if not filtered:
        admin_ui.render_empty_card(
            "没有匹配的文档",
            "试试清空「按标题 / 来源筛选」，或调整语料库筛选。",
        )
        return

    admin_ui.render_documents_table(filtered)

    selected_key = "fs-doc-selected"
    valid_ids = {str(doc.get("id")) for doc in filtered}
    if st.session_state.get(selected_key) not in valid_ids:
        st.session_state.pop(selected_key, None)
    selected_id = st.selectbox(
        "选择文档进行状态查看或删除",
        [str(doc.get("id")) for doc in filtered],
        format_func=_doc_option_label(filtered),
        key=selected_key,
    )
    selected_doc = next(
        (doc for doc in filtered if str(doc.get("id")) == str(selected_id)), {}
    )
    admin_ui.render_document_detail(selected_doc)

    col_status, col_delete = st.columns(2)
    with col_status:
        if st.button(
            "查看完整状态",
            icon=":material/visibility:",
            type="secondary",
            width="stretch",
            key="fs-doc-status-btn",
        ):
            status_code, result = api_request(
                settings,
                "GET",
                f"/api/v1/documents/{selected_id}/status",
                user=user,
            )
            st.session_state.admin_doc_status = {
                "document_id": selected_id,
                "status": status_code,
                "payload": result,
            }
    with col_delete:
        corpus_id = str(selected_doc.get("corpus_id") or "—")
        peers = sum(
            1 for doc in documents if str(doc.get("corpus_id")) == corpus_id
        )
        participates = selected_doc.get("parse_status") == "indexed"
        with st.popover(
            "删除文档",
            icon=":material/delete:",
            width="stretch",
            key="fs-delete-popover",
            help="删除后不可恢复",
        ):
            st.markdown(
                '<div class="fs-danger__title">危险操作 · 不可恢复</div>',
                unsafe_allow_html=True,
            )
            st.caption(f"文档：{selected_doc.get('title') or '未命名文档'}")
            st.markdown(
                '<div class="fs-danger-note">'
                f"<b>影响范围</b> · 语料库 {html.escape(corpus_id)} 中的 1 / {peers} 份文档。"
                f"该文档当前{'参与' if participates else '未参与'}问答端检索；删除后其切片与索引"
                "同步移除，问答端将不再引用该内容，其他文档不受影响。"
                "</div>",
                unsafe_allow_html=True,
            )
            confirmed = st.checkbox(
                "我确认删除该文档及其索引",
                key=f"fs-delete-check-{selected_id}",
            )
            if st.button(
                "确认删除",
                key="fs-delete-confirm-button",
                width="stretch",
                disabled=not confirmed,
            ):
                status_code, result = api_request(
                    settings,
                    "DELETE",
                    f"/api/v1/documents/{selected_id}",
                    user=user,
                )
                if status_code == 200:
                    _clear_health_cache()
                    st.session_state.admin_doc_status = None
                    _set_flash(
                        f"已删除：{selected_doc.get('title') or selected_id}",
                        "该文档的切片与索引已同步移除，问答端不再引用其内容；"
                        "其他文档与语料库不受影响。下一步：如需重新启用该知识，"
                        "请重新接入文档并重建索引。",
                        tag="已同步索引",
                    )
                    st.rerun()
                else:
                    st.error(api_error_message(result))

    stored = st.session_state.get("admin_doc_status")
    if isinstance(stored, dict) and str(stored.get("document_id")) == str(selected_id):
        if stored.get("status") == 200:
            with st.expander("完整状态（API 返回）", expanded=True):
                st.json(stored.get("payload"))
        else:
            st.error(api_error_message(stored.get("payload")))


# ---------------------------------------------------------------------------
# 索引状态（就绪）
# ---------------------------------------------------------------------------
def _render_rebuild_result() -> None:
    result = st.session_state.get("admin_rebuild_result")
    if not isinstance(result, dict):
        return
    corpus_id = str(result.get("corpus_id") or "*")
    doc_count = _count(result.get("doc_count"))
    chunk_count = _count(result.get("chunk_count"))
    admin_ui.render_success(
        title="索引重建完成",
        tag=f"phase · {_phase_label(result.get('phase'))}",
        body=(
            f"范围 {corpus_id} · {doc_count} 份文档 / {chunk_count:,} 个块。"
            "问答端已按新索引提供检索。"
        ),
    )
    admin_ui.render_flow(
        (
            ("重建完成", "索引结构与块统计已刷新。"),
            ("下一步：问答端验证", "用真实问题验证引用是否命中新语料。"),
            ("持续观察", "到「审计检索」查看拒答与引用情况。"),
        )
    )
    col_goto, col_close = st.columns(2)
    with col_goto:
        if st.button(
            "前往审计检索",
            icon=":material/east:",
            type="secondary",
            width="stretch",
            key="fs-rebuild-goto-audit",
        ):
            st.session_state.admin_page = "audit"
            st.rerun()
    with col_close:
        if st.button(
            "关闭提示",
            type="tertiary",
            width="stretch",
            key="fs-rebuild-dismiss",
        ):
            st.session_state.admin_rebuild_result = None
            st.rerun()
    with st.expander("查看重建响应"):
        st.json(result)


def _index_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "就绪 · READINESS / 03",
        "索引状态",
        "让知识可被检索：查看覆盖率、块数与未索引盲区。",
    )
    admin_ui.render_impact(
        "索引是问答端可检索的前提；未索引或解析失败的文档等于问答盲区。"
        "重建范围会直接影响问答端可引用的内容。"
    )
    _render_rebuild_result()

    doc_status, doc_payload = api_request(
        settings, "GET", "/api/v1/documents", user=user
    )
    stats_status, stats_payload = api_request(
        settings, "GET", "/api/v1/index/stats", user=user
    )
    documents = (
        doc_payload
        if doc_status == 200 and isinstance(doc_payload, list)
        else None
    )
    stats = (
        stats_payload
        if stats_status == 200 and isinstance(stats_payload, list)
        else None
    )

    if documents is None and stats is None:
        st.error(
            "索引与文档数据均不可用："
            f"{api_error_message(doc_payload)}；{api_error_message(stats_payload)}"
        )
    elif documents is None:
        st.warning(f"文档统计不可用：{api_error_message(doc_payload)}")
    elif stats is None:
        st.warning(f"索引统计不可用：{api_error_message(stats_payload)}")

    aggregate = _aggregate_stats(stats)
    chunks = _count(aggregate.get("chunk_count")) if aggregate else 0
    total = len(documents) if documents is not None else None
    indexed = (
        sum(1 for doc in documents if doc.get("parse_status") == "indexed")
        if documents is not None
        else None
    )
    unready_docs = (
        [doc for doc in documents if doc.get("parse_status") != "indexed"]
        if documents is not None
        else []
    )
    coverage = (
        f"{indexed / total:.0%}"
        if total and indexed is not None
        else ("—" if documents is not None else "未知")
    )
    coverage_hint = (
        "已索引文档 / 当前账号可见文档"
        if total
        else ("暂无可计算的文档" if documents is not None else "文档统计不可用")
    )
    admin_ui.render_stat_cards(
        (
            {
                "label": "索引覆盖率",
                "value": coverage,
                "hint": coverage_hint,
            },
            {
                "label": "已索引文档",
                "value": f"{indexed} / {total}" if indexed is not None else "—",
                "hint": "索引完成后才可被问答端检索",
                "tone": "ice",
            },
            {
                "label": "索引块数",
                "value": f"{chunks:,}" if aggregate else "—",
                "hint": "检索与引用的最小单元",
                "tone": "ice",
            },
            {
                "label": "未索引文档",
                "value": str(len(unready_docs)) if documents is not None else "—",
                "hint": "这些文档当前是问答盲区",
                "tone": "danger" if unready_docs else "muted",
            },
        )
    )

    if unready_docs:
        preview = []
        for doc in unready_docs[:5]:
            label, _ = admin_ui.parse_status_label(doc.get("parse_status"))
            preview.append(
                f"{doc.get('title') or doc.get('id')} · {label}"
                + (f" · {doc.get('error')}" if doc.get("error") else "")
            )
        admin_ui.render_warn_card(
            f"{len(unready_docs)} 份文档尚未进入索引",
            "这些文档不会出现在问答端的检索结果中。请到「语料管理」检查解析失败原因，"
            "或在「文档接入」补充来源后重建索引。",
            preview,
        )
        if st.button(
            "前往语料管理查看",
            icon=":material/folder:",
            type="secondary",
            key="fs-index-goto-documents",
        ):
            st.session_state.admin_page = "documents"
            st.rerun()

    if stats:
        admin_ui.render_index_table(stats)
    elif stats is not None:
        admin_ui.render_empty_card(
            "索引尚未建立",
            "接入文档后重建索引，问答端才会有可检索的知识块。",
        )

    with st.container(key="fs-panel-rebuild"):
        rebuild_nonce = st.session_state.setdefault("admin_rebuild_nonce", 0)
        st.markdown(
            '<div class="fs-form-section"><b>04</b>重建索引</div>',
            unsafe_allow_html=True,
        )
        corpus_id = st.text_input(
            "重建范围（语料库 ID，* 为全部）",
            value="*",
            key="fs-rebuild-corpus",
            help="重建只刷新索引，不删除原始文档",
        )
        scope = (corpus_id or "*").strip()
        if documents is None:
            affected = "无法计算可见文档数"
        elif scope in {"", "*"}:
            affected = f"{len(documents)} 份可见文档"
        else:
            affected = (
                f"{sum(1 for doc in documents if str(doc.get('corpus_id')) == scope)}"
                " 份可见文档"
            )
        st.caption(f"影响范围：{scope} · {affected}。重建期间问答端可能暂时检索不到最新内容。")
        with st.popover(
            "重建索引",
            icon=":material/restart_alt:",
            type="primary",
            width="stretch",
            key="fs-rebuild-popover",
        ):
            st.markdown(
                '<div class="fs-confirm-note">'
                f"<b>确认影响</b> · 将重建范围 <code>{html.escape(scope)}</code> 的索引"
                f"（{html.escape(affected)}）。重建不会删除原始文档；完成后问答端会按新索引"
                "提供检索与引用。"
                "</div>",
                unsafe_allow_html=True,
            )
            confirmed = st.checkbox(
                "我确认重建该范围的索引", key=f"fs-rebuild-check-{rebuild_nonce}"
            )
            if st.button(
                "确认重建",
                type="primary",
                key="fs-rebuild-confirm-button",
                width="stretch",
                disabled=not confirmed,
            ):
                status_code, result = api_request(
                    settings,
                    "POST",
                    "/api/v1/index/rebuild",
                    user=user,
                    json={"corpus_id": corpus_id or "*"},
                )
                if status_code == 200:
                    st.session_state.admin_rebuild_result = result
                    st.session_state.admin_rebuild_nonce = rebuild_nonce + 1
                    _clear_health_cache()
                    st.rerun()
                else:
                    st.error(api_error_message(result))


# ---------------------------------------------------------------------------
# 评测看板（质量）
# ---------------------------------------------------------------------------
def _eval_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "质量 · QUALITY / 04",
        "评测看板",
        "证明问答可信：评测指标结构与真实空态。",
    )
    admin_ui.render_impact(
        "评测看板用于证明问答端是否可信；一期没有真实评测数据，"
        "因此只展示指标结构，不展示推测值或趋势图。"
    )
    admin_ui.render_empty_card(
        "二期能力 · 评测数据尚未接入",
        "评测运行接口当前尚未开放（/api/v1/eval/runs 为二期实现）。"
        "在真实评测结果产生前，这里不绘制趋势、不填充样例数据。",
    )
    admin_ui.render_eval_cards(
        (
            {
                "metric": "Recall@K · 召回率",
                "definition": (
                    "评测问题集中，标准依据被检索结果召回的比例；"
                    "用于发现语料与索引盲区。"
                ),
            },
            {
                "metric": "引用覆盖率",
                "definition": "回答中附带可核验引用的比例；衡量问答端的可溯源程度。",
            },
            {
                "metric": "拒答率",
                "definition": "问答请求中返回拒答的比例；结合原因分布校准语料、权限与阈值。",
            },
            {
                "metric": "P95 时延",
                "definition": "95% 问答请求的端到端耗时；衡量问答端的响应稳定性。",
            },
        )
    )
    admin_ui.render_warn_card(
        "指标接入后将如何反哺问答端",
        "评测结果会进入同一套「深空金环」视图：只呈现真实运行数据，并与审计检索中的真实问答互相印证。",
        (
            "定位语料盲区：召回率下降时，回到语料管理与索引覆盖率。",
            "校准拒答：结合拒答原因与真实问答语境，避免误拒与漏拒。",
            "验证引用可信：引用覆盖率与审计中的 citation_doc_ids 对照。",
            "发现性能退化：P95 时延变化对应问答端响应体验。",
        ),
    )
    if st.button(
        "查看现有问答事件",
        icon=":material/manage_search:",
        type="secondary",
        key="fs-eval-goto-audit",
    ):
        st.session_state.admin_page = "audit"
        st.rerun()


# ---------------------------------------------------------------------------
# 审计检索（反馈）
# ---------------------------------------------------------------------------
def _action_option(value: str) -> str:
    if not value:
        return "全部动作"
    label, _ = admin_ui.action_label(value)
    return f"{label}（{value}）"


def _audit_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "反馈 · FEEDBACK / 05",
        "审计检索",
        "回看真实问答、拒答与操作留痕。",
    )
    admin_ui.render_impact(
        "审计检索帮助定位问答端答不上来的原因：语料缺失、权限限制或检索阈值。"
        "这里的每条问答事件都来自问答端的真实请求。"
    )

    with st.container(key="fs-panel-audit-filter"):
        with st.form("fs_audit_form", border=False):
            st.markdown(
                '<div class="fs-form-section"><b>01</b>检索范围</div>',
                unsafe_allow_html=True,
            )
            col_user, col_action, col_since = st.columns(3)
            with col_user:
                filter_user = st.text_input(
                    "用户 ID（留空不限）", key="fs-audit-user"
                )
            with col_action:
                action = st.selectbox(
                    "动作",
                    _ACTION_OPTIONS,
                    format_func=_action_option,
                    key="fs-audit-action",
                )
            with col_since:
                since = st.text_input(
                    "起始时间（ISO，如 2026-11-01）",
                    key="fs-audit-since",
                )
            st.markdown(
                '<p class="fs-form-hint">时间按事件 ts 倒序返回；'
                "审计查看行为本身也会留痕。</p>",
                unsafe_allow_html=True,
            )
            col_limit, col_submit = st.columns([1, 2])
            with col_limit:
                limit = st.number_input(
                    "返回条数",
                    min_value=1,
                    max_value=1000,
                    value=100,
                    key="fs-audit-limit",
                )
            with col_submit:
                st.write("")
                submitted = st.form_submit_button(
                    "查询事件", type="secondary", width="stretch"
                )

        if submitted:
            params: dict[str, Any] = {"limit": int(limit)}
            if filter_user:
                params["user_id"] = filter_user
            if action:
                params["action"] = action
            if since:
                params["since"] = since
            status_code, result = api_request(
                settings,
                "GET",
                "/api/v1/audit/events",
                user=user,
                params=params,
            )
            st.session_state.admin_audit_result = {
                "status": status_code,
                "payload": result,
                "params": params,
            }

    stored = st.session_state.get("admin_audit_result")
    if not isinstance(stored, dict):
        admin_ui.render_empty_card(
            "尚未查询审计事件",
            "选择用户、动作或时间范围后查询。默认返回最近 100 条事件。",
        )
        return

    status_code = stored.get("status")
    payload = stored.get("payload")
    if status_code != 200:
        st.error(api_error_message(payload))
        return
    events = payload if isinstance(payload, list) else []
    if not events:
        admin_ui.render_empty_card(
            "没有匹配的审计事件",
            "可扩大时间范围或减少筛选条件。问答端产生提问、回答或拒答后，"
            "事件会出现在这里。",
        )
        return

    qa_events = [
        event for event in events if event.get("action") in {"ANSWER", "REFUSAL", "QUERY"}
    ]
    refusals = [event for event in events if event.get("action") == "REFUSAL"]
    denies = [event for event in events if event.get("action") == "AUTH_DENY"]
    admin_ui.render_stat_cards(
        (
            {
                "label": "返回事件",
                "value": str(len(events)),
                "hint": "按时间倒序",
                "tone": "ice",
            },
            {
                "label": "问答事件",
                "value": str(len(qa_events)),
                "hint": "提问 / 回答 / 拒答",
            },
            {
                "label": "拒答",
                "value": str(len(refusals)),
                "hint": "问答端证据不足时的真实反馈",
                "tone": "muted" if not refusals else "ice",
            },
            {
                "label": "权限拒绝",
                "value": str(len(denies)),
                "hint": "越权访问尝试",
                "tone": "danger" if denies else "muted",
            },
        )
    )
    admin_ui.render_audit_table(events)

    if qa_events:
        st.markdown(
            '<div class="fs-form-section">问答与拒答语境</div>',
            unsafe_allow_html=True,
        )
        st.caption("仅展示接口返回的字段；回答正文若未写入审计，则不在这里补造。")
        for index, event in enumerate(qa_events[:20]):
            label, _ = admin_ui.action_label(event.get("action"))
            context, _ = admin_ui.audit_context(event)
            with st.expander(
                f"{label} · {event.get('user_id') or '—'} · {context}",
                expanded=index == 0,
            ):
                admin_ui.render_audit_detail(event)
                st.json(event)


# ---------------------------------------------------------------------------
# 链路监控（观测）
# ---------------------------------------------------------------------------
def _monitor_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "观测 · OBSERVABILITY / 06",
        "链路监控",
        "看清问答全链路的阶段耗时、慢点与缺失点位。",
    )
    admin_ui.render_impact(
        "链路监控回看问答端的真实请求：每个阶段的耗时与缺失点位一目了然，"
        "用于定位变慢或答不出的环节。监控未开启时不会采集任何数据。"
    )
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


# ---------------------------------------------------------------------------
# 页面入口
# ---------------------------------------------------------------------------
def main() -> None:
    st.set_page_config(
        page_title="FinRAG-Saturn · 管理端",
        page_icon=brand.app_icon(),
        layout="wide",
        initial_sidebar_state="auto",
    )
    theme.inject_theme()
    admin_ui.inject_admin_css()
    settings = Settings.from_env()
    _init_state()
    user = _render_sidebar(settings)

    brand.render_brand_header(
        eyebrow="ADMIN CONSOLE",
        title_prefix="FinRAG",
        title_accent="Saturn",
        tagline="维护语料与索引，让问答端持续可信",
        chips=("语料供给", "索引就绪", "质量评测", "审计回看", "链路观测"),
    )
    _render_flash()

    page = st.session_state.get("admin_page", _DEFAULT_PAGE)
    if page not in _PAGE_KEYS:
        page = _DEFAULT_PAGE
        st.session_state.admin_page = page

    if page == "ingest":
        _ingest_page(settings, user)
    elif page == "documents":
        _documents_page(settings, user)
    elif page == "index":
        _index_page(settings, user)
    elif page == "eval":
        _eval_page(settings, user)
    elif page == "monitor":
        _monitor_page(settings, user)
    else:
        _audit_page(settings, user)


main()
