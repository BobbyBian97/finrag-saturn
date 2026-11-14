"""管理端入口（Streamlit）：登录门禁 + 文档接入 / 语料管理 / 索引状态 /
评测看板 / 审计检索 / 用户与安全。

管理端是问答端的支撑轨道：每个页面都说明「对问答端的影响」，
关键操作给出下一步与问答端结果。全部数据仍经 REST API 获取；
三员账号通过 Bearer 会话访问 API，页面按角色双重限制。

启动：
    python -m streamlit run src/finrag_saturn/ui/admin_app.py
"""
from __future__ import annotations

import html
from pathlib import Path
from typing import Any

import streamlit as st

from finrag_saturn.config import Settings
from finrag_saturn.ui import browser_state, theme
from finrag_saturn.ui.api_client import api_error_message, api_request
from finrag_saturn.ui.components import admin_ui, brand

_SUPPORTED = ["pdf", "docx", "html", "htm", "xlsx", "csv", "txt", "md"]
_DATA_LEVELS = ("internal", "public", "sensitive")
_MANAGED_ROLES = ("sysadmin", "secadmin", "auditor")
_ADMIN_COOKIE = "finrag_admin_token"
_ACTION_OPTIONS = [
    "",
    "QUERY",
    "ANSWER",
    "REFUSAL",
    "DOC_UPLOAD",
    "DOC_DELETE",
    "DOC_READ",
    "INDEX_REBUILD",
    "INDEX_READ",
    "AUDIT_VIEW",
    "AUTH_DENY",
    "AUTH_LOGIN",
    "AUTH_LOGOUT",
    "LOGIN_FAILED",
    "ACCOUNT_LOCKED",
    "PASSWORD_CHANGE",
    "PASSWORD_RESET",
    "USER_CREATE",
    "USER_UPDATE",
    "ACCOUNT_UNLOCK",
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
    (
        "安全",
        "三员分立 · 账号治理",
        (("users", "用户与安全", ":material/manage_accounts:"),),
    ),
)

# 双层限制的前端一半：服务端按角色鉴权，UI 同时过滤导航并校验 dispatch。
_ROLE_PAGES: dict[str, frozenset[str]] = {
    "sysadmin": frozenset({"ingest", "documents", "index", "eval"}),
    "secadmin": frozenset({"users"}),
    "auditor": frozenset({"audit"}),
}
_ROLE_DEFAULT_PAGE = {
    "sysadmin": "ingest",
    "secadmin": "users",
    "auditor": "audit",
}
_ROLE_HEADER = {
    "sysadmin": {
        "tagline": "维护语料与索引，让问答端持续可信",
        "chips": ("语料供给", "索引就绪", "质量评测"),
    },
    "secadmin": {
        "tagline": "守护账号与权限边界，让三员各司其职",
        "chips": ("三员分立", "账号治理", "口令策略"),
    },
    "auditor": {
        "tagline": "回看真实问答与操作留痕，验证合规",
        "chips": ("审计回看", "防篡改", "留存合规"),
    },
}

_LEVEL_OPTION_LABELS = {
    "internal": "内部 · internal",
    "public": "公开 · public",
    "sensitive": "敏感 · sensitive",
}


# ---------------------------------------------------------------------------
# 状态与通用工具
# ---------------------------------------------------------------------------
def _init_state() -> None:
    st.session_state.setdefault("admin_page", None)
    st.session_state.setdefault("admin_token", None)
    st.session_state.setdefault("admin_identity", None)
    st.session_state.setdefault("admin_expires", None)
    st.session_state.setdefault("admin_must_change", False)
    st.session_state.setdefault("admin_ingest_result", None)
    st.session_state.setdefault("admin_rebuild_result", None)
    st.session_state.setdefault("admin_doc_status", None)
    st.session_state.setdefault("admin_audit_result", None)
    if not st.session_state.get("admin_token") and not st.session_state.get(
        "_admin_cookie_discarded"
    ):
        restored = browser_state.read_cookie(_ADMIN_COOKIE)
        if restored:
            st.session_state.admin_token = restored


def _queue_admin_cookie_op(action: str, token: str = "") -> None:
    st.session_state["_admin_cookie_op"] = (action, token)


def _flush_admin_cookie_op() -> None:
    """渲染 Cookie 写入/清除脚本；脚本随本次页面下发后由浏览器执行。"""
    op = st.session_state.pop("_admin_cookie_op", None)
    if not op:
        return
    action, token = op
    if action == "set" and token:
        browser_state.set_cookie(_ADMIN_COOKIE, token)
    else:
        browser_state.delete_cookie(_ADMIN_COOKIE)


def _set_page(page: str) -> None:
    st.session_state.admin_page = page
    _sync_page_param(page)


def _sync_page_param(page: str) -> None:
    """把当前管理页写入 URL，刷新后回到同一页（仍按角色二次校验）。"""
    if str(st.query_params.get("page") or "") != page:
        st.query_params["page"] = page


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


def _identity() -> dict[str, Any]:
    identity = st.session_state.get("admin_identity")
    return identity if isinstance(identity, dict) else {}


def _identity_username() -> str:
    return str(_identity().get("username") or "anonymous")


def _identity_role() -> str:
    return str(_identity().get("role") or "")


def _set_gate_notice(text: str) -> None:
    st.session_state["admin_gate_notice"] = text


def _render_gate_notice() -> None:
    notice = st.session_state.pop("admin_gate_notice", None)
    if notice:
        st.markdown(
            f'<div class="fs-gate__notice" role="status">{html.escape(str(notice))}</div>',
            unsafe_allow_html=True,
        )


def _clear_all_admin_state() -> None:
    for key in [item for item in st.session_state if str(item).startswith("admin_")]:
        del st.session_state[key]


def _clear_health_cache() -> None:
    _fetch_health_snapshot.clear()


def _api(
    settings: Settings,
    method: str,
    path: str,
    *,
    user: str | None = None,
    **kwargs: Any,
) -> tuple[int, Any]:
    """管理端统一 API 调用：自动注入 Bearer 会话；401 时回登录页。"""
    token = st.session_state.get("admin_token")
    status, payload = api_request(
        settings,
        method,
        path,
        user=user or _identity_username(),
        token=token,
        **kwargs,
    )
    if status == 401:
        st.session_state["_admin_cookie_discarded"] = True
        _queue_admin_cookie_op("clear")
        _clear_all_admin_state()
        _clear_health_cache()
        _set_gate_notice("会话已失效，请重新登录。")
        st.rerun()
    return status, payload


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
# 登录门禁：登录 / 强制改密 / 会话校验 / 退出
# ---------------------------------------------------------------------------
def _login_error(payload: Any) -> str:
    """登录失败统一提示，不区分「账号不存在 / 口令错误 / 无管理端权限」。"""
    message = api_error_message(payload).strip()
    if not message or message in {"{}", "None"}:
        return "登录失败：用户名或密码错误，或该账号无管理端权限。"
    return message


def _handle_logout(settings: Settings) -> None:
    """退出登录：best-effort 吊销服务端会话，清空管理端状态与健康缓存。"""
    token = st.session_state.get("admin_token")
    if token:
        api_request(settings, "POST", "/api/v1/auth/logout", token=token)
    st.session_state["_admin_cookie_discarded"] = True
    _queue_admin_cookie_op("clear")
    _clear_all_admin_state()
    _clear_health_cache()
    if "page" in st.query_params:
        del st.query_params["page"]
    st.session_state["_gate_form_nonce"] = (
        int(st.session_state.get("_gate_form_nonce") or 0) + 1
    )
    _set_gate_notice("已退出登录。")
    st.rerun()


def _render_login_page(settings: Settings) -> None:
    _left, center, _right = st.columns([1, 1.15, 1])
    with center:
        with st.container(key="fs-gate"):
            st.markdown(
                '<div class="fs-gate">'
                f'{brand.mark_img(css_class="fs-gate__mark", alt="FinRAG Saturn 品牌符号")}'
                '<div class="fs-gate__eyebrow">ADMIN CONSOLE · ACCESS CONTROL</div>'
                '<h1 class="fs-gate__title">FinRAG '
                '<span class="fs-gate__accent">Saturn</span></h1>'
                '<p class="fs-gate__text">管理端仅面向授权人员。'
                "<br/>请使用三员账号登录，登录与账号操作均记入安全审计。</p>"
                "</div>",
                unsafe_allow_html=True,
                anchors=False,
            )
            _render_gate_notice()
            nonce = int(st.session_state.get("_gate_form_nonce") or 0)
            error: str | None = None
            with st.form(f"fs_admin_login_form_{nonce}", border=False):
                username = st.text_input(
                    "用户名",
                    placeholder="用户名",
                    key=f"fs-login-username-{nonce}",
                    label_visibility="collapsed",
                )
                password = st.text_input(
                    "密码",
                    type="password",
                    placeholder="密码",
                    key=f"fs-login-password-{nonce}",
                    label_visibility="collapsed",
                )
                submitted = st.form_submit_button(
                    "登录管理端", type="primary", width="stretch"
                )
            if submitted:
                name = username.strip()
                if not name or not password:
                    error = "请输入用户名和密码。"
                else:
                    status, payload = api_request(
                        settings,
                        "POST",
                        "/api/v1/auth/login",
                        json={"username": name, "password": password},
                    )
                    if (
                        status == 200
                        and isinstance(payload, dict)
                        and payload.get("token")
                    ):
                        identity = payload.get("user")
                        st.session_state.admin_token = str(payload["token"])
                        st.session_state.admin_identity = (
                            identity if isinstance(identity, dict) else {}
                        )
                        st.session_state.admin_expires = payload.get("expires_at")
                        st.session_state.admin_must_change = bool(
                            payload.get("must_change_password")
                            or (
                                isinstance(identity, dict)
                                and identity.get("must_change_password")
                            )
                        )
                        if st.session_state.admin_must_change:
                            st.session_state["_admin_cookie_discarded"] = True
                            _queue_admin_cookie_op("clear")
                        else:
                            st.session_state.pop("_admin_cookie_discarded", None)
                            _queue_admin_cookie_op(
                                "set", str(payload["token"])
                            )
                        st.session_state["_gate_form_nonce"] = nonce + 1
                        _clear_health_cache()
                        st.rerun()
                    else:
                        error = _login_error(payload)
            if error:
                st.markdown(
                    f'<div class="fs-gate__error" role="alert">{html.escape(error)}</div>',
                    unsafe_allow_html=True,
                )
            session_hours = getattr(settings, "auth_session_hours", 8)
            idle_minutes = getattr(settings, "auth_idle_minutes", 30)
            st.markdown(
                f'<div class="fs-gate__hint">会话最长 {session_hours} 小时 · '
                f"空闲 {idle_minutes} 分钟自动退出 · 连续登录失败将临时锁定账号</div>",
                unsafe_allow_html=True,
            )


def _render_change_password_page(settings: Settings) -> None:
    token = st.session_state.get("admin_token")
    if not token:
        _render_login_page(settings)
        return
    username = str(_identity().get("username") or "—")
    _left, center, _right = st.columns([1, 1.15, 1])
    with center:
        with st.container(key="fs-gate"):
            st.markdown(
                '<div class="fs-gate">'
                f'{brand.mark_img(css_class="fs-gate__mark", alt="FinRAG Saturn 品牌符号")}'
                '<div class="fs-gate__eyebrow">SECURITY · PASSWORD ROTATION</div>'
                '<h1 class="fs-gate__title">请设置<span class="fs-gate__accent">新密码</span></h1>'
                f'<p class="fs-gate__text">账号 {html.escape(username)} 首次登录、口令过期或'
                "已被重置，必须先修改密码才能进入管理端。</p>"
                "</div>",
                unsafe_allow_html=True,
                anchors=False,
            )
            st.markdown(
                '<p class="fs-gate__form-hint">新口令至少 12 位，包含大写、小写、数字、'
                "特殊字符中的至少 3 类；不得包含用户名，且不能与最近 5 次口令相同。"
                "修改成功后所有会话将失效，需要重新登录。</p>",
                unsafe_allow_html=True,
            )
            nonce = int(st.session_state.get("_change_form_nonce") or 0)
            error: str | None = None
            with st.form(f"fs_admin_change_form_{nonce}", border=False):
                old_password = st.text_input(
                    "当前密码",
                    type="password",
                    placeholder="当前密码",
                    key=f"fs-change-old-{nonce}",
                    label_visibility="collapsed",
                )
                new_password = st.text_input(
                    "新密码",
                    type="password",
                    placeholder="新密码",
                    key=f"fs-change-new-{nonce}",
                    label_visibility="collapsed",
                )
                confirm_password = st.text_input(
                    "确认新密码",
                    type="password",
                    placeholder="再次输入新密码",
                    key=f"fs-change-confirm-{nonce}",
                    label_visibility="collapsed",
                )
                submitted = st.form_submit_button(
                    "修改密码并重新登录", type="primary", width="stretch"
                )
            if submitted:
                if not old_password or not new_password or not confirm_password:
                    error = "请完整填写当前密码、新密码与确认新密码。"
                elif new_password != confirm_password:
                    error = "两次输入的新密码不一致。"
                elif new_password == old_password:
                    error = "新密码不能与当前密码相同。"
                else:
                    status, payload = api_request(
                        settings,
                        "POST",
                        "/api/v1/auth/change-password",
                        token=token,
                        json={
                            "old_password": old_password,
                            "new_password": new_password,
                        },
                    )
                    if (
                        status == 200
                        and isinstance(payload, dict)
                        and payload.get("ok")
                    ):
                        st.session_state["_admin_cookie_discarded"] = True
                        _queue_admin_cookie_op("clear")
                        _clear_all_admin_state()
                        _clear_health_cache()
                        st.session_state["_change_form_nonce"] = nonce + 1
                        st.session_state["_gate_form_nonce"] = (
                            int(st.session_state.get("_gate_form_nonce") or 0) + 1
                        )
                        _set_gate_notice("密码已更新，请使用新密码重新登录。")
                        st.rerun()
                    elif status == 401:
                        _clear_all_admin_state()
                        _set_gate_notice("会话已失效，请重新登录。")
                        st.rerun()
                    else:
                        error = (
                            api_error_message(payload).strip()
                            or "修改密码失败，请稍后重试。"
                        )
            if error:
                st.markdown(
                    f'<div class="fs-gate__error" role="alert">{html.escape(error)}</div>',
                    unsafe_allow_html=True,
                )
            if st.button(
                "取消并退出登录",
                type="tertiary",
                width="stretch",
                key="fs-change-cancel",
            ):
                _handle_logout(settings)
            st.markdown(
                '<div class="fs-gate__hint">修改密码与登录失败均写入安全审计</div>',
                unsafe_allow_html=True,
            )


def _verify_identity(settings: Settings) -> bool:
    """校验缓存会话；401/403 清状态回登录，网络失败沿用缓存身份。"""
    token = st.session_state.get("admin_token")
    if not token:
        return False
    status, payload = api_request(settings, "GET", "/api/v1/auth/me", token=token)
    if status in (401, 403):
        st.session_state["_admin_cookie_discarded"] = True
        _queue_admin_cookie_op("clear")
        _clear_all_admin_state()
        _clear_health_cache()
        _set_gate_notice("会话已失效，请重新登录。")
        st.rerun()
        return False
    if status == 200 and isinstance(payload, dict):
        st.session_state.admin_identity = payload
        st.session_state.admin_must_change = bool(payload.get("must_change_password"))
    return True


def _require_login(settings: Settings) -> bool:
    """门禁：无 token 不发任何网络请求；强制改密优先于业务页面。"""
    if not st.session_state.get("admin_token"):
        _render_login_page(settings)
        return False
    if not st.session_state.get("admin_must_change"):
        _verify_identity(settings)
    if st.session_state.get("admin_must_change"):
        _render_change_password_page(settings)
        return False
    return True


# ---------------------------------------------------------------------------
# 侧栏：紧凑品牌 + 分组导航 + 问答端健康
# ---------------------------------------------------------------------------
@st.cache_data(ttl=120, show_spinner=False)
def _fetch_health_snapshot(
    api_base_url: str, timeout: float, token: str
) -> dict[str, Any]:
    """问答端健康摘要：只取现有 API，失败时保留状态码供界面标注占位。"""
    settings = Settings(api_base_url=api_base_url, timeout=timeout)
    doc_status, documents = api_request(
        settings, "GET", "/api/v1/documents", token=token
    )
    index_status, stats = api_request(
        settings, "GET", "/api/v1/index/stats", token=token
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


def _render_health(settings: Settings, token: str) -> None:
    snapshot = _fetch_health_snapshot(settings.api_base_url, settings.timeout, token)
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
            "hint": "由安全审计员在审计检索中查看",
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


def _render_sidebar(settings: Settings, role: str, token: str) -> None:
    with st.sidebar:
        brand.render_compact_brand(subtitle="管理端 · 支撑轨道")
        identity = _identity()
        username = str(identity.get("username") or "—")
        role_text, _ = admin_ui.role_label(role)
        dept = str(identity.get("dept") or "").strip()
        meta = role_text + (f" · {dept}" if dept else "")
        st.markdown(
            '<div class="fs-session-current">'
            '<span class="fs-session-current__dot"></span>'
            "<div>"
            f'<div class="fs-session-current__title">{html.escape(username)}</div>'
            f'<div class="fs-session-current__meta">{html.escape(meta)}</div>'
            "</div></div>",
            unsafe_allow_html=True,
        )
        if st.button(
            "退出登录",
            icon=":material/logout:",
            type="tertiary",
            width="stretch",
            key="fs-admin-logout",
        ):
            _handle_logout(settings)

        allowed = _ROLE_PAGES.get(role, frozenset())
        current = st.session_state.get("admin_page")
        active_styles: list[str] = []
        for group, hint, items in _NAV_GROUPS:
            visible = [item for item in items if item[0] in allowed]
            if not visible:
                continue
            st.markdown(
                f'<div class="fs-nav-group">{html.escape(group)}'
                f'<span class="fs-nav-group__hint">{html.escape(hint)}</span></div>',
                unsafe_allow_html=True,
            )
            for page_key, label, icon in visible:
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

        if role == "sysadmin":
            st.divider()
            _render_health(settings, token)
        st.markdown(
            f'<div class="fs-side-foot">API · '
            f"<b>{html.escape(settings.api_base_url)}</b></div>",
            unsafe_allow_html=True,
        )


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
            _set_page("index")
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
                status, payload = _api(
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
    status, payload = _api(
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
            status_code, result = _api(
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
                status_code, result = _api(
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
            ("持续观察", "拒答与引用情况由安全审计员在审计检索中复核。"),
        )
    )
    col_goto, col_close = st.columns(2)
    with col_goto:
        if st.button(
            "前往语料管理",
            icon=":material/east:",
            type="secondary",
            width="stretch",
            key="fs-rebuild-goto-documents",
        ):
            _set_page("documents")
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

    doc_status, doc_payload = _api(
        settings, "GET", "/api/v1/documents", user=user
    )
    stats_status, stats_payload = _api(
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
            _set_page("documents")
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
                status_code, result = _api(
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
    st.caption("审计与问答事件回看由安全审计员执行；系统管理员无审计查看权限。")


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
            status_code, result = _api(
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
# 用户与安全（安全管理员）
# ---------------------------------------------------------------------------
def _render_temp_password_notice() -> None:
    temp = st.session_state.get("admin_temp_password")
    if not isinstance(temp, dict) or not temp.get("password"):
        return
    admin_ui.render_temp_password(
        username=str(temp.get("username") or "—"),
        password=str(temp.get("password") or ""),
        action=str(temp.get("action") or "创建用户"),
    )
    if st.button(
        "已保存，关闭提示",
        icon=":material/check:",
        type="tertiary",
        key="fs-temp-pass-dismiss",
    ):
        st.session_state.pop("admin_temp_password", None)
        st.rerun()


def _render_create_user_form(settings: Settings, user: str) -> None:
    with st.container(key="fs-panel-user-create"):
        nonce = st.session_state.setdefault("admin_user_form_nonce", 0)
        with st.form(f"fs_user_create_form_{nonce}", border=False):
            st.markdown(
                '<div class="fs-form-section"><b>01</b>创建账号</div>',
                unsafe_allow_html=True,
            )
            col_name, col_dept = st.columns(2)
            with col_name:
                username = st.text_input(
                    "用户名",
                    key=f"fs-user-name-{nonce}",
                    placeholder="例如：zhangsan",
                )
            with col_dept:
                dept = st.text_input(
                    "部门（可选）",
                    key=f"fs-user-dept-{nonce}",
                    placeholder="例如：信息科技部",
                )
            role = st.selectbox(
                "角色",
                _MANAGED_ROLES,
                index=len(_MANAGED_ROLES) - 1,
                format_func=lambda value: admin_ui.role_label(value)[0],
                key=f"fs-user-role-new-{nonce}",
                help="系统管理员：语料与索引；安全管理员：用户管理；安全审计员：审计检索。",
            )
            st.markdown(
                '<p class="fs-form-hint">创建成功后生成一次性临时密码；账号首次登录必须'
                "修改密码。创建、改角色、禁用、重置与解锁均写入安全审计。</p>",
                unsafe_allow_html=True,
            )
            submitted = st.form_submit_button(
                "创建用户", type="primary", width="stretch"
            )
        if submitted:
            name = username.strip()
            if not name:
                st.warning("请填写用户名。")
                return
            body: dict[str, Any] = {"username": name, "role": role}
            if dept.strip():
                body["dept"] = dept.strip()
            status, payload = _api(
                settings,
                "POST",
                "/api/v1/users",
                user=user,
                json=body,
            )
            if status == 200 and isinstance(payload, dict):
                created = payload.get("user")
                created = created if isinstance(created, dict) else {}
                role_text, _ = admin_ui.role_label(role)
                st.session_state.admin_temp_password = {
                    "username": str(created.get("username") or name),
                    "password": str(payload.get("temporary_password") or ""),
                    "action": "创建用户",
                }
                st.session_state.admin_user_form_nonce = nonce + 1
                _set_flash(
                    f"已创建账号：{created.get('username') or name}",
                    f"角色 {role_text} · 部门 {dept.strip() or '—'}。"
                    "请将一次性临时密码通过安全渠道交付本人；"
                    "该账号首次登录必须修改密码。",
                    tag="待改密",
                )
                st.rerun()
            else:
                st.error(api_error_message(payload))


def _user_option_label(users: list[dict[str, Any]]) -> Any:
    lookup = {str(item.get("id")): item for item in users}

    def _format(user_id: str) -> str:
        item = lookup.get(str(user_id), {})
        role_text, _ = admin_ui.role_label(item.get("role"))
        status_text, _ = admin_ui.user_status(item)
        return f"{item.get('username') or '—'} · {role_text} · {status_text}"

    return _format


def _render_user_actions(
    settings: Settings, user: str, users: list[dict[str, Any]]
) -> None:
    if not users:
        return
    selected_id = st.selectbox(
        "选择账号进行管理",
        [str(item.get("id")) for item in users],
        format_func=_user_option_label(users),
        key="fs-user-selected",
    )
    target = next(
        (item for item in users if str(item.get("id")) == str(selected_id)), {}
    )
    if not target:
        return
    identity = _identity()
    is_self = str(target.get("id")) == str(identity.get("id") or "")
    target_name = str(target.get("username") or "—")
    role_text, _ = admin_ui.role_label(target.get("role"))
    status_text, _ = admin_ui.user_status(target)

    with st.container(key="fs-panel-user-actions"):
        st.markdown(
            '<div class="fs-form-section"><b>02</b>账号操作</div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            '<div class="fs-detail__meta">'
            f"目标 · {html.escape(target_name)} · {html.escape(role_text)}"
            f" · 状态 {html.escape(status_text)}</div>",
            unsafe_allow_html=True,
        )
        if is_self:
            st.caption("当前登录账号不可在此修改角色、禁用或重置口令。")

        col_role, col_state = st.columns(2)
        with col_role:
            current_role = str(target.get("role") or "sysadmin")
            options = list(_MANAGED_ROLES)
            index = options.index(current_role) if current_role in options else 0
            new_role = st.selectbox(
                "角色",
                options,
                index=index,
                format_func=lambda value: admin_ui.role_label(value)[0],
                key=f"fs-user-role-{selected_id}",
                disabled=is_self,
            )
            if st.button(
                "更新角色",
                icon=":material/manage_accounts:",
                type="secondary",
                width="stretch",
                key=f"fs-user-role-btn-{selected_id}",
                disabled=is_self or new_role == current_role,
            ):
                status_code, result = _api(
                    settings,
                    "PATCH",
                    f"/api/v1/users/{selected_id}",
                    user=user,
                    json={"role": new_role},
                )
                if status_code == 200:
                    new_role_text, _ = admin_ui.role_label(new_role)
                    _set_flash(
                        f"已更新角色：{target_name}",
                        f"角色已调整为 {new_role_text}。该账号下一次请求起按新角色鉴权。",
                        tag="已生效",
                    )
                    st.rerun()
                else:
                    st.error(api_error_message(result))
        with col_state:
            if target.get("disabled"):
                if st.button(
                    "启用账号",
                    icon=":material/lock_open:",
                    type="secondary",
                    width="stretch",
                    key=f"fs-user-enable-{selected_id}",
                    disabled=is_self,
                ):
                    status_code, result = _api(
                        settings,
                        "PATCH",
                        f"/api/v1/users/{selected_id}",
                        user=user,
                        json={"disabled": False},
                    )
                    if status_code == 200:
                        _set_flash(
                            f"已启用账号：{target_name}",
                            "账号可重新登录；此前会话不会恢复，登录后按口令策略执行。",
                            tag="已生效",
                        )
                        st.rerun()
                    else:
                        st.error(api_error_message(result))
            else:
                with st.popover(
                    "禁用账号",
                    icon=":material/block:",
                    width="stretch",
                    key=f"fs-user-disable-popover-{selected_id}",
                    disabled=is_self,
                ):
                    st.markdown(
                        '<div class="fs-danger-note"><b>禁用影响</b> · '
                        f"账号 {html.escape(target_name)} 将立即无法登录，"
                        "现有全部会话同时失效；该操作写入安全审计。</div>",
                        unsafe_allow_html=True,
                    )
                    confirmed = st.checkbox(
                        "我确认禁用该账号",
                        key=f"fs-user-disable-check-{selected_id}",
                    )
                    if st.button(
                        "确认禁用",
                        key=f"fs-user-disable-confirm-{selected_id}",
                        width="stretch",
                        disabled=not confirmed,
                    ):
                        status_code, result = _api(
                            settings,
                            "PATCH",
                            f"/api/v1/users/{selected_id}",
                            user=user,
                            json={"disabled": True},
                        )
                        if status_code == 200:
                            _set_flash(
                                f"已禁用账号：{target_name}",
                                "该账号已无法登录，全部会话已失效。如需恢复，请启用账号。",
                                tag="已吊销会话",
                            )
                            st.rerun()
                        else:
                            st.error(api_error_message(result))

        col_reset, col_unlock = st.columns(2)
        with col_reset:
            with st.popover(
                "重置密码",
                icon=":material/key:",
                width="stretch",
                key=f"fs-user-reset-popover-{selected_id}",
                disabled=is_self,
            ):
                st.markdown(
                    '<div class="fs-confirm-note"><b>重置影响</b> · '
                    f"为账号 {html.escape(target_name)} 生成一次性临时密码，"
                    "其全部会话立即失效，下次登录必须修改密码。</div>",
                    unsafe_allow_html=True,
                )
                confirmed = st.checkbox(
                    "我确认重置该账号密码",
                    key=f"fs-user-reset-check-{selected_id}",
                )
                if st.button(
                    "确认重置",
                    key=f"fs-user-reset-confirm-{selected_id}",
                    width="stretch",
                    disabled=not confirmed,
                ):
                    status_code, result = _api(
                        settings,
                        "POST",
                        f"/api/v1/users/{selected_id}/reset-password",
                        user=user,
                    )
                    if status_code == 200 and isinstance(result, dict):
                        reset_user = result.get("user")
                        reset_user = (
                            reset_user if isinstance(reset_user, dict) else target
                        )
                        st.session_state.admin_temp_password = {
                            "username": str(
                                reset_user.get("username") or target_name
                            ),
                            "password": str(
                                result.get("temporary_password") or ""
                            ),
                            "action": "重置密码",
                        }
                        _set_flash(
                            f"已重置密码：{target_name}",
                            "该账号全部会话已失效。请通过安全渠道交付一次性临时密码，"
                            "并要求下次登录立即修改。",
                            tag="待改密",
                        )
                        st.rerun()
                    else:
                        st.error(api_error_message(result))
        with col_unlock:
            if st.button(
                "解锁账号",
                icon=":material/lock_open:",
                type="secondary",
                width="stretch",
                key=f"fs-user-unlock-{selected_id}",
                disabled=is_self or status_text != "锁定",
            ):
                status_code, result = _api(
                    settings,
                    "POST",
                    f"/api/v1/users/{selected_id}/unlock",
                    user=user,
                )
                if status_code == 200:
                    _set_flash(
                        f"已解锁账号：{target_name}",
                        "登录失败计数已清零，账号可使用正确口令重新登录。",
                        tag="已解锁",
                    )
                    st.rerun()
                else:
                    st.error(api_error_message(result))
            if status_text != "锁定":
                st.caption("仅锁定状态账号可执行解锁。")


def _users_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "安全 · SECURITY / 06",
        "用户与安全",
        "三员分立：维护管理端账号、角色与口令生命周期。",
    )
    admin_ui.render_impact(
        "账号与角色决定问答端可见语料范围；禁用、重置口令与解锁会立即改变该账号的"
        "访问能力，全部操作写入安全审计。",
        label="对权限与审计的影响",
    )
    _render_temp_password_notice()

    status, payload = _api(settings, "GET", "/api/v1/users", user=user)
    if status != 200:
        st.error(api_error_message(payload))
        return
    users = payload if isinstance(payload, list) else []
    if not users:
        admin_ui.render_empty_card(
            "暂无管理端账号",
            "当前没有可管理的账号。请先通过 API 或 CLI 创建首名安全管理员，"
            "再由安全管理员维护三员账号。",
        )
        _render_create_user_form(settings, user)
        return

    disabled = sum(1 for item in users if item.get("disabled"))
    locked = sum(
        1 for item in users if admin_ui.user_status(item)[0] == "锁定"
    )
    pending = sum(
        1 for item in users if admin_ui.user_status(item)[0] == "待改密"
    )
    secadmins = sum(1 for item in users if item.get("role") == "secadmin")
    admin_ui.render_stat_cards(
        (
            {
                "label": "账号总数",
                "value": str(len(users)),
                "hint": "管理端可治理账号",
                "tone": "ice",
            },
            {
                "label": "安全管理员",
                "value": str(secadmins),
                "hint": "用户管理职责；至少保留一名可用账号",
                "tone": "muted" if not secadmins else "",
            },
            {
                "label": "禁用 / 锁定",
                "value": f"{disabled} / {locked}",
                "hint": "禁用账号 / 锁定期账号",
                "tone": "danger" if disabled or locked else "muted",
            },
            {
                "label": "待改密",
                "value": str(pending),
                "hint": "首次登录或口令重置后",
                "tone": "ice" if pending else "muted",
            },
        )
    )
    admin_ui.render_users_table(users)
    _render_create_user_form(settings, user)
    _render_user_actions(settings, user, users)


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
    _flush_admin_cookie_op()
    if not _require_login(settings):
        return

    role = _identity_role()
    token = str(st.session_state.get("admin_token") or "")
    allowed = _ROLE_PAGES.get(role, frozenset())
    if not allowed:
        with st.sidebar:
            brand.render_compact_brand(subtitle="管理端 · 支撑轨道")
            if st.button(
                "退出登录",
                icon=":material/logout:",
                type="tertiary",
                width="stretch",
                key="fs-admin-logout-no-role",
            ):
                _handle_logout(settings)
        brand.render_brand_header(
            eyebrow="ADMIN CONSOLE",
            title_prefix="FinRAG",
            title_accent="Saturn",
            tagline="当前账号无管理端角色",
            chips=("访问受限",),
        )
        admin_ui.render_warn_card(
            "当前账号无管理端权限",
            "该账号角色不在系统管理员、安全管理员、安全审计员范围内，"
            "无法进入管理端页面。请联系安全管理员核对账号角色。",
        )
        return

    requested = str(st.query_params.get("page") or "")
    page = requested if requested in allowed else st.session_state.get("admin_page")
    if page not in allowed:
        page = _ROLE_DEFAULT_PAGE[role]
    st.session_state.admin_page = page
    _sync_page_param(page)

    _render_sidebar(settings, role, token)
    header = _ROLE_HEADER.get(
        role,
        {
            "tagline": "维护语料与索引，让问答端持续可信",
            "chips": ("语料供给", "索引就绪", "质量评测"),
        },
    )
    brand.render_brand_header(
        eyebrow="ADMIN CONSOLE",
        title_prefix="FinRAG",
        title_accent="Saturn",
        tagline=str(header["tagline"]),
        chips=header["chips"],
    )
    _render_flash()

    # dispatch 二次校验：非法页面回落到该角色默认页。
    page = st.session_state.get("admin_page")
    if page not in allowed:
        page = _ROLE_DEFAULT_PAGE[role]
        _set_page(page)
    user = _identity_username()

    if page == "ingest":
        _ingest_page(settings, user)
    elif page == "documents":
        _documents_page(settings, user)
    elif page == "index":
        _index_page(settings, user)
    elif page == "eval":
        _eval_page(settings, user)
    elif page == "users":
        _users_page(settings, user)
    else:
        _audit_page(settings, user)


main()
